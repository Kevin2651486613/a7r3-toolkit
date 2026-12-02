"""Offline tests for Pico BootROM injector token handling and record framing."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
PICO_DIR = ROOT.parent / 'pico'
sys.path.insert(0, str(PICO_DIR))
import inject_payload as ip  # noqa: E402


def complement_for(token: int) -> int:
    """Compute a uint32 C such that crc32(V || C) == 0xFFFFFFFF (test helper)."""
    return (zlib.crc32(struct.pack('<I', token)) & 0xffffffff) ^ 0xffffffff


class InjectPayloadTests(unittest.TestCase):
    def test_extract_token_from_boot0_synthetic_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'boot0.bin'
            # Test arbitrary synthetic token 0x12345678
            token = 0x12345678
            comp = complement_for(token)
            buf = bytearray(0x400)
            struct.pack_into('<II', buf, 0x200, token, comp)
            p.write_bytes(buf)
            self.assertEqual(ip.extract_token_from_boot0(p), token)

            # Corrupt complement -> rejected
            buf[0x207] ^= 0x01
            p.write_bytes(buf)
            with self.assertRaisesRegex(ValueError, 'crc32'):
                ip.extract_token_from_boot0(p)

            # Truncated image -> rejected
            p.write_bytes(buf[:0x204])
            with self.assertRaisesRegex(ValueError, 'too short'):
                ip.extract_token_from_boot0(p)

    def test_build_self_proof_payload(self):
        stub = ip.build_self_proof_payload(0x2007)
        self.assertEqual(len(stub), 20)
        code, fn = struct.unpack_from('<II', stub, 12)
        self.assertEqual(code, 0x2007)
        self.assertEqual(fn, 0xFFFF0D0B)

    def test_make_records_framing_and_crc(self):
        payload = bytes(range(256)) * 20  # 5120 B -> two MEM_WRITE chunks (4084 + 1036)
        token = 0xCAFEBABE
        recs = ip.make_records(payload, token)
        self.assertEqual(len(recs), 5)

        def decode(r):
            length, rtype, value = struct.unpack_from('<IHI', r, 0)
            body = r[:-4]
            (crc,) = struct.unpack_from('<I', r, len(r) - 4)
            self.assertEqual(len(body), length)
            self.assertEqual(zlib.crc32(body) & 0xffffffff, crc)
            return rtype, value, body[10:]

        self.assertEqual(decode(recs[0]), (0x0000, token, b''))
        self.assertEqual(decode(recs[1]), (0x0001, 0xFE020000, payload[:4084]))
        self.assertEqual(decode(recs[2]), (0x0001, 0xFE020000 + 4084, payload[4084:]))
        self.assertEqual(decode(recs[3]), (0xFFFF, 0xFE020001, b''))
        self.assertEqual(decode(recs[4]), (0x0000, token, b''))


if __name__ == '__main__':
    unittest.main()
