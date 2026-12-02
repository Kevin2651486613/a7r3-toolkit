"""Inject an ARMv7 payload through the Sony CXD90045 BootROM serial boot.

Uses the pp16 sender reset flow (`zve10_uart_pp 16`, push-pull for the A7R3 Multi
port) and loads a payload from either a binary file (--file) or the built-in
0x2007 LED self-proof stub (--self-proof). The payload is loaded at 0xFE020000
and entered at 0xFE020001 (Thumb).

The BootROM unlock token V is never hardcoded. Supply it from an existing
boot0 backup (--boot0 nflashaB0.read1.bin, verifying crc32(V || C) == 0xFFFFFFFF)
or directly via --token. Neither V nor C is ever printed or written to logs.

    python pico/inject_payload.py --port COMx ^
        --boot0 ../linux/session/.../nflashaB0.read1.bin ^
        --file prebuilt/stage1.bin --duration 6 --record-gap 0.0144
"""
import argparse
import hashlib
import json
import struct
import time
import zlib
from pathlib import Path

from pico_link import Link

VERSION = b'zve10_uart_pp 16'
ACCEPTED = (b'zve10_uart_od 15', b'zve10_uart_pp 16')
LOAD = 0xFE020000
ENTRY = 0xFE020001
# The ROM's record limit is 4086 payload bytes (14 B of header/CRC on top of
# a 4100 B frame), but 4086 is not a multiple of 4 and would leave every
# following MEM_WRITE misaligned. 4084 stays under the limit and keeps the
# load address word-aligned.
CHUNK = 4084
BOOTROM_LED_FN = 0xFFFF0D0B  # Thumb entry of ROM LED error blink routine


def extract_token_from_boot0(boot0_path: Path) -> int:
    """Read (V, C) from boot0+0x200 and verify BootROM crc32(V || C) == 0xFFFFFFFF."""
    path = Path(boot0_path)
    with path.open('rb') as handle:
        handle.seek(0x200)
        raw = handle.read(8)
    if len(raw) != 8:
        raise ValueError(f'boot0 image too short to contain token at +0x200: {path}')
    if (zlib.crc32(raw) & 0xffffffff) != 0xffffffff:
        raise ValueError(f'boot0+0x200 failed BootROM crc32(V || C) == 0xFFFFFFFF check: {path}')
    return struct.unpack_from('<I', raw, 0)[0]


def parse_token_arg(raw: str) -> int:
    """Parse an unsigned 32-bit hex token string."""
    val = int(raw.strip(), 16)
    if not 0 <= val <= 0xffffffff:
        raise ValueError('token must fit in uint32')
    return val


def build_self_proof_payload(code: int = 0x2007) -> bytes:
    """Build the 20-byte Thumb self-proof stub invoking BootROM LED blink(code).

    Layout at 0xFE020000 (entered at 0xFE020001):
      02 48        ldr r0, [pc, #8]    ; -> 0xFE02000C (code)
      03 49        ldr r1, [pc, #12]   ; -> 0xFE020010 (0xFFFF0D0B)
      08 47        bx  r1
      00 bf x 3    nop
      <code:u32>   0x00002007 (1 long + 7 short flashes)
      <addr:u32>   0xFFFF0D0B
    """
    return struct.pack(
        '<6HII',
        0x4802, 0x4903, 0x4708,
        0xbf00, 0xbf00, 0xbf00,
        code & 0xffffffff,
        BOOTROM_LED_FN,
    )


def rec(rtype: int, value: int, payload: bytes = b'') -> bytes:
    body = struct.pack('<IHI', 10 + len(payload), rtype, value) + payload
    return body + struct.pack('<I', zlib.crc32(body) & 0xffffffff)


def make_records(payload: bytes, token: int) -> list[bytes]:
    if not 0 <= token <= 0xffffffff:
        raise ValueError('token must be uint32')
    out = [rec(0x0000, token)]
    off = 0
    while off < len(payload):
        chunk = payload[off:off + CHUNK]
        out.append(rec(0x0001, LOAD + off, chunk))
        off += len(chunk)
    out.append(rec(0xffff, ENTRY))
    out.append(rec(0x0000, token))
    return out


def idle(status):
    return (status['mode'] == 0 and status['gpio_function'] == 5 and
            not status['pull_up'] and not status['pull_down'] and
            not status['push_pull_build'] and not status['blob_pending'])


def run(port, payload, token, payload_name='', duration=90, record_gap=0.0144, group_gap=0.05,
        reset_delay=0.1, reset=True, max_groups=0):
    records = make_records(payload, token)
    result = {'port': port, 'firmware': VERSION.decode(),
              'payload_file': payload_name,
              'payload_size': len(payload),
              'payload_sha256': hashlib.sha256(payload).hexdigest(),
              'payload_hex_head': payload[:32].hex(),
              'records': len(records),
              'record_lengths': [len(r) for r in records],
              'group_bytes': sum(len(r) for r in records),
              'record_gap_s': record_gap, 'group_gap_s': group_gap,
              'reset_delay_s': reset_delay, 'reset': reset,
              'groups': [], 'resets': 1 if reset else 0}
    link = None
    try:
        link = Link(port)
        fw = link.exchange(1)
        if fw not in ACCEPTED:
            raise RuntimeError('Unexpected firmware %r (need od 15 or pp 16)' % fw)
        result['firmware'] = fw.decode()
        result['before'] = link.status()
        if not idle(result['before']):
            raise RuntimeError('Pico must be idle input without pulls')

        link.exchange(3, b'\x01')
        if reset:
            link.exchange(2)          # GP27 reset pulse
            time.sleep(reset_delay)
        print(f'{"RESET + " if reset else ""}group: '
              f'{len(payload)} B, {len(records)} records, '
              f'{result["group_bytes"]} B on the wire', flush=True)

        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            if max_groups and len(result['groups']) >= max_groups:
                break
            t0 = time.monotonic()
            for record in records:
                link.exchange(4, record)
                time.sleep(record_gap)
            dt = time.monotonic() - t0
            result['groups'].append(round(dt, 4))
            if len(result['groups']) % 10 == 1:
                print(f'  group {len(result["groups"])}: {dt:.3f} s', flush=True)
            time.sleep(group_gap)

        link.exchange(3, b'\x00')
        result['after'] = link.status()
        if not idle(result['after']):
            raise RuntimeError('Pico did not return to idle input')
        result['passed'] = True
    finally:
        if link:
            try:
                link.exchange(3, b'\x00')
            except Exception as error:
                result['cleanup_error'] = str(error)
            finally:
                link.serial.close()
        dest = Path(__file__).parent / 'logs' / (
            f'inject-payload-{time.strftime("%Y%m%d-%H%M%S")}.json')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        print('LOG:', dest, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--port', required=True)
    tok_grp = parser.add_mutually_exclusive_group(required=True)
    tok_grp.add_argument('--boot0', type=Path,
                         help='read unlock token from boot0 backup at +0x200 (never logged)')
    tok_grp.add_argument('--token',
                         help='32-bit hex unlock token V (never logged)')
    pay_grp = parser.add_mutually_exclusive_group(required=True)
    pay_grp.add_argument('--file', type=Path, help='payload binary to load at 0xFE020000')
    pay_grp.add_argument('--self-proof', action='store_true',
                         help='inject 20-byte 0x2007 (1L7S) LED blink stub')
    parser.add_argument('--self-proof-code', type=lambda v: int(v, 0), default=0x2007,
                        help='custom LED code for --self-proof (default: 0x2007)')
    parser.add_argument('--duration', type=int, default=90)
    parser.add_argument('--record-gap', type=float, default=0.0144)
    parser.add_argument('--group-gap', type=float, default=0.05)
    parser.add_argument('--reset-delay', type=float, default=0.1)
    parser.add_argument('--groups', type=int, default=0,
                        help='stop after N groups (default: until --duration)')
    parser.add_argument('--no-reset', action='store_true',
                        help='cold-boot method: no reset pulse')
    args = parser.parse_args()

    token = extract_token_from_boot0(args.boot0) if args.boot0 else parse_token_arg(args.token)
    if args.self_proof:
        data = build_self_proof_payload(args.self_proof_code)
        payload_name = f'<self-proof:{args.self_proof_code:#x}>'
    else:
        data = args.file.read_bytes()
        payload_name = str(args.file)
    if not data:
        raise SystemExit('empty payload')
    if len(data) > 8168:
        print(f'WARNING: {len(data)} B exceeds the 8168 B direct BootROM injection limit')
    run(args.port, data, token, payload_name, args.duration, args.record_gap,
        args.group_gap, args.reset_delay, reset=not args.no_reset, max_groups=args.groups)
