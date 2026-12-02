#!/usr/bin/env python3
"""Read-only A7R3 eMMC geometry, SDM2/MBR block0 inspection, and layout export."""
from __future__ import annotations

import hashlib
import os
import re
import struct
import uuid
from pathlib import Path

import a7r3_common as common

WHOLE_AREA_CANDIDATES = ("nflasha", "nflashaB0", "nflashaB1", "mmcblk0boot0", "mmcblk0boot1")
BOOT_AREA_NAMES = ("nflashaB0", "nflashaB1", "mmcblk0boot0", "mmcblk0boot1")
PART_NAME_RE = re.compile(r"^(?:nflasha(?:\d+|B[01])?|mmcblk0(?:p\d+|boot[01])?)$")

LAYOUT_COMMAND = (
    "for p in /sys/class/block/nflasha* /sys/class/block/mmcblk0*; do "
    "[ -e \"$p\" ] || continue; echo DEVICE:$p; "
    "for f in dev size start ro; do echo FIELD:$f; "
    "busybox cat \"$p/$f\" 2>/dev/null; done; done"
)
INFO_COMMAND = (
    "for p in /sys/class/block/nflasha/device /sys/class/block/mmcblk0/device "
    "/sys/class/mmc_host/mmc*/* /sys/bus/mmc/devices/*; do "
    "[ -d \"$p\" ] || continue; "
    "for f in cid csd manfid oemid name date hwrev fwrev; do "
    "if [ -f \"$p/$f\" ]; then echo FILE:$p/$f; busybox cat \"$p/$f\"; fi; "
    "done; done"
)


def parse_proc_partitions(partitions_text: str) -> dict[str, tuple[int, int, int]]:
    proc: dict[str, tuple[int, int, int]] = {}
    for line in partitions_text.splitlines():
        fields = line.split()
        if len(fields) != 4:
            continue
        name = fields[3]
        if not PART_NAME_RE.fullmatch(name):
            continue
        if not all(f.isdecimal() for f in fields[:3]) or name in proc:
            raise ValueError("Malformed or duplicate /proc/partitions entry: " + line)
        proc[name] = (int(fields[0]), int(fields[1]), int(fields[2]) * 1024)
    return proc


def parse_sysfs_layout(layout_text: str) -> dict[str, dict[str, str]]:
    devices: dict[str, dict[str, str]] = {}
    device = field = None
    for line in layout_text.splitlines():
        if line.startswith("DEVICE:"):
            path = line[7:].strip()
            name = path.rsplit("/", 1)[-1]
            if not PART_NAME_RE.fullmatch(name):
                raise ValueError("Unexpected eMMC sysfs device: " + path)
            if name in devices:
                raise ValueError("Duplicate eMMC sysfs device: " + name)
            device, field = name, None
            devices[device] = {}
        elif line.startswith("FIELD:"):
            field = line[6:].strip()
            if device is None or field not in ("dev", "size", "start", "ro") or field in devices[device]:
                raise ValueError("Unexpected or duplicate sysfs field")
            devices[device][field] = ""
        elif line.strip():
            if device is None or field is None or devices[device][field]:
                raise ValueError("Malformed eMMC sysfs value")
            devices[device][field] = line.strip()
    return devices


def load_expected_tsv(tsv_path: Path) -> dict[str, tuple[int, int]]:
    expected: dict[str, tuple[int, int]] = {}
    for line in tsv_path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, start, size = line.split()
        expected[name] = (int(start, 0), int(size, 0))
    return expected


def validate(
    partitions_text: str,
    layout_text: str,
    expected_tsv: Path | None = None,
) -> dict[str, int]:
    """Cross-check ``/proc/partitions`` and ``/sys/class/block`` capacities.

    Returns a dictionary of validated whole-area regions (``nflasha``, plus any
    exposed boot areas such as ``nflashaB0``/``nflashaB1`` or ``mmcblk0boot*``)
    mapped to their exact byte counts.
    """
    proc = parse_proc_partitions(partitions_text)
    devices = parse_sysfs_layout(layout_text)
    if not proc or "nflasha" not in proc:
        raise ValueError("Missing /dev/nflasha in /proc/partitions")

    if devices:
        if set(devices) != set(proc):
            raise ValueError(
                "eMMC /proc/partitions and sysfs device sets differ: proc=%s sysfs=%s"
                % (sorted(proc), sorted(devices))
            )
    else:
        raise ValueError("Missing /sys/class/block entries for eMMC validation")

    expected = load_expected_tsv(expected_tsv) if expected_tsv else None
    if expected is not None:
        missing = [k for k in expected if k not in devices]
        if missing:
            raise ValueError("Missing expected partitions: " + ", ".join(missing))

    identities: set[tuple[int, int]] = set()
    sizes: dict[str, int] = {}
    starts: dict[str, int] = {}

    for name, fields in devices.items():
        dev = fields.get("dev", "")
        if not re.fullmatch(r"\d+:\d+", dev) or not fields.get("size", "").isdecimal():
            raise ValueError("Missing eMMC identity or capacity: " + name)
        major, minor = map(int, dev.split(":"))
        size = int(fields["size"]) * 512
        if (major, minor) in identities or proc[name] != (major, minor, size):
            raise ValueError("eMMC proc/sysfs identity or capacity mismatch: " + name)
        identities.add((major, minor))
        if size <= 0 or size % 4096 or size >= 2 ** 32 or fields.get("ro") not in ("0", "1"):
            raise ValueError("Unsupported eMMC capacity/alignment/state: " + name)
        sizes[name] = size

        is_whole = name in ("nflasha", "mmcblk0") or name in BOOT_AREA_NAMES
        if not is_whole:
            if not fields.get("start", "").isdecimal():
                raise ValueError("Missing partition start: " + name)
            start_bytes = int(fields["start"]) * 512
            starts[name] = start_bytes
            if expected is not None and name in expected:
                if (start_bytes, size) != expected[name]:
                    raise ValueError("Partition differs from expected layout: " + name)
        elif fields.get("start", "") not in ("", "0"):
            raise ValueError("Whole area has nonzero start: " + name)

    user_size = sizes["nflasha"]
    for name, start_bytes in starts.items():
        if name.startswith("nflasha") and start_bytes + sizes[name] > user_size:
            raise ValueError(f"Partition {name} extends beyond nflasha user area")

    regions: dict[str, int] = {"nflasha": user_size}
    for boot_name in BOOT_AREA_NAMES:
        if boot_name in sizes:
            bsize = sizes[boot_name]
            if bsize < 131072 or bsize % 131072 or bsize > 32 * 1048576:
                raise ValueError("Unsupported boot-area capacity: " + boot_name)
            regions[boot_name] = bsize
    return regions


def parse_sdm2_block0(data: bytes) -> dict:
    """Parse block 0 (512+ bytes) for Sony SDM2 (``642800.1``) and/or DOS MBR."""
    if len(data) < 512:
        raise ValueError(f"Block 0 data too short ({len(data)} bytes < 512)")

    result: dict = {
        "has_sdm2": False,
        "sdm2_endian": None,
        "version": None,
        "entry_count": 0,
        "entries": [],
        "zero_size_slots": [],
        "monotonic_nonempty": True,
        "has_mbr_sig": data[0x1FE:0x200] == b"\x55\xAA",
        "mbr_primary": [],
    }

    if result["has_mbr_sig"]:
        for idx in range(4):
            off = 0x1BE + idx * 16
            boot_ind, ptype, lba_start, lba_size = struct.unpack_from("<B3xB3xII", data, off)
            if ptype or lba_size:
                result["mbr_primary"].append(
                    {
                        "slot": idx + 1,
                        "boot": boot_ind,
                        "type": hex(ptype),
                        "lba_start": lba_start,
                        "sectors": lba_size,
                        "start_bytes": lba_start * 512,
                        "size_bytes": lba_size * 512,
                    }
                )

    endian = None
    version_str = None
    if data[0:8] == b"642800.1":
        endian = "<" if struct.unpack_from("<I", data, 8)[0] <= 64 else ">"
        version_str = "642800.1"
    elif struct.unpack_from("<II", data, 0) == (0x36343238, 0x30302E31):
        endian = "<"
        version_str = "642800.1"
    else:
        be_hi, be_lo = struct.unpack_from(">II", data, 0)
        if be_hi == 0x36343238 and be_lo == 0x30302E31:
            endian = ">"
            version_str = "642800.1"

    if endian is not None:
        count = struct.unpack_from(endian + "I", data, 8)[0]
        if 1 <= count <= 30 and 0x20 + count * 16 <= len(data):
            result["has_sdm2"] = True
            result["sdm2_endian"] = "little" if endian == "<" else "big"
            result["version"] = version_str
            result["entry_count"] = count
            prev_end = 0
            for idx in range(count):
                start_b, size_b, ptype, flag = struct.unpack_from(
                    endian + "IIII", data, 0x20 + idx * 16
                )
                entry = {
                    "index": idx + 1,
                    "name": f"nflasha{idx + 1}",
                    "start_bytes": start_b,
                    "size_bytes": size_b,
                    "type": hex(ptype),
                    "flag": hex(flag),
                }
                result["entries"].append(entry)
                if size_b == 0:
                    result["zero_size_slots"].append(entry["name"])
                else:
                    if start_b < prev_end:
                        result["monotonic_nonempty"] = False
                    prev_end = start_b + size_b

    return result


def collect(camera) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, cmd in (
        ("partitions", "busybox cat /proc/partitions"),
        ("layout", LAYOUT_COMMAND),
    ):
        reply = common.command(camera.dev, "emmc_" + key, cmd, 30)
        if reply["exit_code"]:
            raise RuntimeError("eMMC metadata query failed: " + key)
        result[key] = reply["output"]
    return result


def dispatch(camera, request: dict, session: Path, write_mode: bool) -> dict:
    """Query live eMMC geometry and optional sysfs chip identity."""
    expected = request.get("expect_version")
    expected_bytes = expected.encode("ascii") if expected else common.EXPECTED_VERSION
    for _ in range(2):
        common.check_version(camera, expected_bytes)
    result = collect(camera)
    try:
        result["regions"] = validate(result["partitions"], result["layout"])
    except ValueError as exc:
        result["layout_error"] = str(exc)
    reply = common.command(camera.dev, "emmc_identity", INFO_COMMAND, 30)
    if reply["exit_code"]:
        raise RuntimeError("eMMC identity query failed")
    result.update(
        action="emmc-info",
        identity=reply["output"],
        identity_available=bool(reply["output"].strip()),
        privacy="CID may contain a device serial; redact before sharing",
    )
    return result


def probe_sdm2(camera, request: dict, session: Path, write_mode: bool) -> dict:
    """Read first 4 KiB of /dev/nflasha via verified /tmp_bt tmpfs and decode block 0."""
    mounts_res = common.command(camera.dev, "sdm2_mounts", "busybox cat /proc/mounts", 20)
    if mounts_res["exit_code"]:
        raise RuntimeError("Failed to read /proc/mounts")
    if not re.search(r"^\S+\s+/tmp_bt\s+tmpfs\b", mounts_res["output"], re.M):
        raise RuntimeError("/tmp_bt is not tmpfs; refusing temporary staging")

    algo = common.detect_camera_hash_algo(camera.dev)
    stage_dir = f"/tmp_bt/sdm2-{uuid.uuid4().hex[:8]}"
    stage_file = f"{stage_dir}/blk0.bin"
    created = False
    try:
        mk = common.command(camera.dev, "sdm2_mkdir", f"busybox mkdir -m 700 {stage_dir}", 20)
        if mk["exit_code"]:
            raise RuntimeError("Failed to create /tmp_bt staging dir")
        created = True
        hash_cmd = (
            f"busybox sha256sum {stage_file}"
            if algo == "sha256"
            else (f"busybox md5sum {stage_file}" if algo == "md5" else f"busybox wc -c < {stage_file}")
        )
        dd_cmd = (
            f"busybox dd if=/dev/nflasha of={stage_file} bs=4096 count=1 2>/dev/null && {hash_cmd}"
        )
        dd_res = common.command(camera.dev, "sdm2_dd", dd_cmd, 30)
        if dd_res["exit_code"]:
            raise RuntimeError("Failed reading /dev/nflasha block 0: " + dd_res["output"])
        resp, data = common.read_path(camera, stage_file)
        if resp not in (0, 1) or len(data) != 4096:
            raise RuntimeError(f"Short block 0 read: resp={resp!r} len={len(data)}")
        if algo == "sha256":
            m = re.search(r"([0-9a-fA-F]{64})", dd_res["output"])
            if not m or hashlib.sha256(data).hexdigest() != m.group(1).lower():
                raise RuntimeError("Block 0 camera/host SHA-256 mismatch")
        elif algo == "md5":
            m = re.search(r"([0-9a-fA-F]{32})", dd_res["output"])
            if not m or hashlib.md5(data).hexdigest() != m.group(1).lower():
                raise RuntimeError("Block 0 camera/host MD5 mismatch")
    finally:
        if created:
            common.command(
                camera.dev,
                "sdm2_cleanup",
                f"busybox rm -f {stage_file}; busybox rmdir {stage_dir}",
                20,
            )

    out_bin = session / "nflasha-block0-4k.bin"
    fd = os.open(out_bin, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    common.restore_owner(out_bin)

    parsed = parse_sdm2_block0(data)
    return {
        "action": "sdm2-probe",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "saved_file": out_bin.name,
        "parsed": parsed,
    }


def export_layout_tsv(
    layout_text: str,
    out_path: Path,
    sdm2_info: dict | None = None,
) -> Path:
    """Write ``name offset size`` TSV from validated sysfs layout (or SDM2 entries)."""
    devices = parse_sysfs_layout(layout_text)
    rows: list[tuple[str, int, int]] = []
    for name, fields in devices.items():
        if re.fullmatch(r"nflasha\d+", name):
            start_b = int(fields["start"]) * 512
            size_b = int(fields["size"]) * 512
            rows.append((name, start_b, size_b))
    rows.sort(key=lambda item: int(item[0].removeprefix("nflasha")))
    if not rows and sdm2_info and sdm2_info.get("has_sdm2"):
        for entry in sdm2_info["entries"]:
            if entry["size_bytes"] > 0:
                rows.append((entry["name"], entry["start_bytes"], entry["size_bytes"]))

    lines = [
        "# Verified A7R3 user-area partition layout for a7r3_verify.py slices.",
        "# Columns: name offset size",
    ]
    for name, start_b, size_b in rows:
        lines.append(f"{name:<10} {start_b:<12} {size_b}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
