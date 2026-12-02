#!/usr/bin/env python3
"""Two-pass A7R3 BootROM dump (0xffff0000-0xffff5fff) over the service terminal.

Method:
1. Verify ``/tmp_bt`` (or allow-listed tmpfs) is a ``tmpfs`` mount.
2. Upload ``helpers/bootrom-reader/read_page.elf`` (460 bytes) into a fresh
   directory inside that tmpfs, verify byte size and camera-side hash.
3. Run ``read_page.elf`` one 4 KiB page at a time (starting with page 0) across
   two independent passes and verify byte-for-byte equality.
4. Remove the temporary helper and directory and confirm removal.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import time
import uuid
from pathlib import Path

import a7r3_common as common

BASE = 0xFFFF0000
PAGE = 0x1000
MAX_PAGES = 6
HELPER = common.ROOT / "helpers" / "bootrom-reader" / "read_page.elf"
CHUNK = 114
HELPER_TMPFS_CHOICES = ("/tmp_bt", "/tmp_network", "/tmp_ipsec")


def hex_bytes(output: str) -> str:
    lines = []
    for line in re.split(r"[\r\n]+", output or ""):
        line = line.strip()
        if line and re.fullmatch(r"[0-9a-fA-F]+", line):
            lines.append(line)
    return "".join(lines)


def _shell(dev, name: str, cmd: str, timeout: float = 30.0) -> dict:
    return common.command(dev, name, cmd, timeout)


def check_mounts(dev, helper_tmpfs: str) -> None:
    result = _shell(dev, "mounts", "busybox cat /proc/mounts", 20)
    if result["exit_code"] != 0:
        raise RuntimeError("cannot read /proc/mounts")
    pattern = r"(?:^|\n)\S+\s+%s\s+tmpfs\b" % re.escape(helper_tmpfs)
    if not re.search(pattern, result["output"]):
        raise RuntimeError(f"{helper_tmpfs} is not tmpfs; refusing to write helper")


def make_helper_dir(dev, helper_tmpfs: str) -> str:
    helper_dir = f"{helper_tmpfs}/br.{uuid.uuid4().hex[:8]}"
    result = _shell(dev, "mkdir_br", f"busybox mkdir -m 700 {common.shquote(helper_dir)}", 20)
    if result["exit_code"] != 0:
        raise RuntimeError("mkdir failed for helper staging: " + result["output"])
    return helper_dir


def upload_helper(camera, helper_dir: str) -> dict:
    data = HELPER.read_bytes()
    expected_sha = hashlib.sha256(data).hexdigest()
    expected_md5 = hashlib.md5(data).hexdigest()
    target_elf = helper_dir + "/read_page.elf"
    target_b64 = helper_dir + "/read_page.b64"
    algo = common.detect_camera_hash_algo(camera.dev)

    method = "filecontrol"
    try:
        common.write_path(camera, target_elf, data)
    except Exception:
        method = "base64"
        encoded = base64.b64encode(data).decode("ascii")
        for index in range(0, len(encoded), CHUNK):
            chunk = encoded[index : index + CHUNK]
            cmd = "printf '%s' " + common.shquote(chunk) + " >> " + common.shquote(target_b64)
            res = _shell(camera.dev, "upload%d" % (index // CHUNK), cmd, 20)
            if res["exit_code"] != 0:
                raise RuntimeError("helper upload failed at chunk %d" % (index // CHUNK))
        dec = _shell(
            camera.dev,
            "decode",
            f"busybox base64 -d {common.shquote(target_b64)} > {common.shquote(target_elf)}",
            20,
        )
        if dec["exit_code"] != 0:
            raise RuntimeError("base64 decode failed: " + dec["output"])

    sz = _shell(camera.dev, "size", "busybox wc -c < " + common.shquote(target_elf), 20)
    m_sz = re.search(r"(\d+)", sz["output"])
    if sz["exit_code"] != 0 or not m_sz or int(m_sz.group(1)) != len(data):
        raise RuntimeError("uploaded helper size mismatch: " + sz["output"])

    if algo == "sha256":
        h = _shell(camera.dev, "hash", "busybox sha256sum " + common.shquote(target_elf), 20)
        m_h = re.search(r"([0-9a-fA-F]{64})", h["output"])
        if h["exit_code"] != 0 or not m_h or m_h.group(1).lower() != expected_sha:
            raise RuntimeError("uploaded helper SHA-256 mismatch")
    elif algo == "md5":
        h = _shell(camera.dev, "hash", "busybox md5sum " + common.shquote(target_elf), 20)
        m_h = re.search(r"([0-9a-fA-F]{32})", h["output"])
        if h["exit_code"] != 0 or not m_h or m_h.group(1).lower() != expected_md5:
            raise RuntimeError("uploaded helper MD5 mismatch")

    ch = _shell(camera.dev, "chmod", "busybox chmod 700 " + common.shquote(target_elf), 20)
    if ch["exit_code"] != 0:
        raise RuntimeError("chmod 700 failed: " + ch["output"])

    return {
        "method": method,
        "size": len(data),
        "sha256": expected_sha,
        "camera_hash_algo": algo or "none",
    }


def read_page(dev, helper_dir: str, index: int) -> bytes:
    command = "%s/read_page.elf %d" % (common.shquote(helper_dir), index)
    result = _shell(dev, "page%d" % index, command, 40)
    if result["exit_code"] != 0:
        raise RuntimeError("page %d failed with exit %s" % (index, result["exit_code"]))
    digits = hex_bytes(result["output"])
    if len(digits) != PAGE * 2:
        raise RuntimeError(
            "page %d returned %d hex chars, expected %d" % (index, len(digits), PAGE * 2)
        )
    return bytes.fromhex(digits)


def cleanup(dev, helper_dir: str) -> bool:
    command = "busybox rm -f %s %s" % (
        common.shquote(helper_dir + "/read_page.b64"),
        common.shquote(helper_dir + "/read_page.elf"),
    )
    _shell(dev, "cleanup_files", command, 20)
    _shell(dev, "cleanup_dir", "busybox rmdir " + common.shquote(helper_dir), 20)
    result = _shell(dev, "cleanup_check", "busybox ls -ld " + common.shquote(helper_dir) + " 2>/dev/null", 20)
    return result["exit_code"] != 0


def run_bootrom_dump(
    camera,
    out: Path,
    *,
    pages: int = MAX_PAGES,
    passes: int = 2,
    helper_tmpfs: str = "/tmp_bt",
    keep_helper: bool = False,
    expected_version: bytes = common.EXPECTED_VERSION,
) -> dict:
    if not 1 <= pages <= MAX_PAGES:
        raise ValueError(f"pages must be 1..{MAX_PAGES}")
    if passes not in (1, 2):
        raise ValueError("passes must be 1 or 2")
    if helper_tmpfs not in HELPER_TMPFS_CHOICES:
        raise ValueError("helper_tmpfs must be one of: " + ", ".join(HELPER_TMPFS_CHOICES))
    if not HELPER.is_file():
        raise FileNotFoundError("helper not found: " + str(HELPER))

    (out / "pages").mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        common.check_version(camera, expected_version)

    result: dict = {
        "scope": "two-pass 4 KiB-page BootROM read via /dev/mem read-only mmap",
        "firmware": expected_version.decode("ascii", "replace"),
        "base": hex(BASE),
        "page_size": PAGE,
        "pages": pages,
        "passes": passes,
        "helper": {
            "file": str(HELPER.relative_to(common.ROOT)),
            "size": HELPER.stat().st_size,
            "sha256": hashlib.sha256(HELPER.read_bytes()).hexdigest(),
        },
        "helper_tmpfs": helper_tmpfs,
        "pass_data": [],
        "two_pass_match": None,
        "helper_removed": False,
        "completed": False,
    }

    helper_dir = None
    try:
        check_mounts(camera.dev, helper_tmpfs)
        helper_dir = make_helper_dir(camera.dev, helper_tmpfs)
        result["helper_dir"] = helper_dir
        result["helper_upload"] = upload_helper(camera, helper_dir)

        pass_blobs: list[bytes] = []
        for pass_number in range(1, passes + 1):
            segments: list[bytes] = []
            for index in range(pages):
                print(f"bootrom pass {pass_number} page {index + 1}/{pages}", flush=True)
                data = read_page(camera.dev, helper_dir, index)
                segment = out / "pages" / f"pass{pass_number}_seg{index}.bin"
                segment.write_bytes(data)
                segments.append(data)
                result["pass_data"].append(
                    {
                        "pass": pass_number,
                        "index": index,
                        "address": hex(BASE + index * PAGE),
                        "file": str(segment.relative_to(out)),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
            pass_blobs.append(b"".join(segments))

        dump = pass_blobs[0]
        if passes == 2:
            result["two_pass_match"] = pass_blobs[0] == pass_blobs[1]
            if not result["two_pass_match"]:
                raise RuntimeError("BootROM two passes differ")
        (out / "dump.bin").write_bytes(dump)
        result["dump_size"] = len(dump)
        result["dump_sha256"] = hashlib.sha256(dump).hexdigest()
        (out / "SHA256SUMS").write_text(
            f"{result['dump_sha256']}  dump.bin\n", encoding="utf-8", newline="\n"
        )
        result["completed"] = True
    except Exception as exc:
        result["error"] = repr(exc)
        raise
    finally:
        if helper_dir and not keep_helper:
            try:
                result["helper_removed"] = cleanup(camera.dev, helper_dir)
            except Exception as exc:  # noqa: BLE001
                result["helper_removed"] = f"error: {exc!r}"
        (out / "manifest.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        common.restore_tree_owner(out)
    return result


def dispatch(
    camera,
    request: dict,
    session: Path,
    write_mode: bool,
    authorized_exec: bool = False,
) -> dict:
    """Server action dispatcher for ``bootrom-dump`` on the single active session."""
    if not authorized_exec:
        raise ValueError("bootrom-dump requires --owner-authorized-exec")
    pages = request.get("pages", MAX_PAGES)
    passes = request.get("passes", 2)
    helper_tmpfs = request.get("helper_tmpfs", "/tmp_bt")
    keep_helper = bool(request.get("keep_helper", False))
    expected = request.get("expect_version")
    expected_bytes = expected.encode("ascii") if expected else common.EXPECTED_VERSION

    if type(pages) is not int or not 1 <= pages <= MAX_PAGES:
        raise ValueError(f"pages must be 1..{MAX_PAGES}")
    if type(passes) is not int or passes not in (1, 2):
        raise ValueError("passes must be 1 or 2")

    out = Path(session) / (time.strftime("bootrom-%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    out.mkdir(mode=0o700)
    common.restore_owner(out)

    result = run_bootrom_dump(
        camera,
        out,
        pages=pages,
        passes=passes,
        helper_tmpfs=helper_tmpfs,
        keep_helper=keep_helper,
        expected_version=expected_bytes,
    )
    return {
        "action": "bootrom-dump",
        "out_dir": str(out),
        "completed": result["completed"],
        "pages": pages,
        "passes": passes,
        "dump_size": result.get("dump_size"),
        "dump_sha256": result.get("dump_sha256"),
        "two_pass_match": result.get("two_pass_match"),
        "helper_removed": result.get("helper_removed"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="output directory")
    parser.add_argument("--pages", type=int, default=MAX_PAGES)
    parser.add_argument("--passes", type=int, default=2, choices=(1, 2))
    parser.add_argument("--keep-helper", action="store_true")
    parser.add_argument("--helper-tmpfs", choices=HELPER_TMPFS_CHOICES, default="/tmp_bt")
    parser.add_argument("--owner-authorized-exec", action="store_true")
    parser.add_argument("--driver", default="libusb")
    parser.add_argument("--auto-driver", action="store_true")
    parser.add_argument("--force-model", action="store_true")
    args = parser.parse_args()

    if not args.owner_authorized_exec:
        raise SystemExit("refusing to execute: pass --owner-authorized-exec")

    out = args.out.resolve() if args.out else common.default_out("a7r3-bootrom-")
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    print("OUTPUT:", out, flush=True)

    def callback(camera):
        camera.readHasp()
        camera.setTerminalEnable(True)
        try:
            common.drain(camera.dev, 0.5)
            run_bootrom_dump(
                camera,
                out,
                pages=args.pages,
                passes=args.passes,
                helper_tmpfs=args.helper_tmpfs,
                keep_helper=args.keep_helper,
            )
        finally:
            camera.setTerminalEnable(False)

    common.connect(
        callback,
        driver=args.driver,
        auto_driver=args.auto_driver,
        force_model=args.force_model,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
