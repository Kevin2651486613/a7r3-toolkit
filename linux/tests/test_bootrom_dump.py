import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_bootrom_dump as bootrom_dump
import a7r3_verify as verify


class FakeBootromCamera:
    def __init__(self, *, allow_filecontrol_write=True, fail_page=None, flip_pass2=False):
        self.allow_filecontrol_write = allow_filecontrol_write
        self.fail_page = fail_page
        self.flip_pass2 = flip_pass2
        self.files = {}
        self.dirs = {"/tmp_bt"}
        self.dev = self
        self.page_reads = {}
        self.rom = bytes((i & 0xFF) for i in range(6 * 4096))

    def _session_read(self, path, sink=None):
        if path == "/version.txt":
            return 0, b"37113_08.2019110603\n"
        raise RuntimeError("0x10000006")

    def _session_write(self, path, data):
        if not self.allow_filecontrol_write:
            raise RuntimeError("FileControl WRITE unsupported")
        self.files[path] = data

    def _session_command(self, name, text, timeout):
        if text in ("busybox", "busybox --list"):
            return {"exit_code": 0, "output": "Currently defined functions:\n\tcat, mkdir, rmdir, rm, wc, sha256sum, chmod, ls, base64\n"}
        if text == "busybox cat /proc/mounts":
            return {"exit_code": 0, "output": "tmpfs /tmp_bt tmpfs rw,size=16m 0 0\n"}
        if text.startswith("busybox mkdir -m 700 "):
            d = text.split()[-1].strip("'")
            self.dirs.add(d)
            return {"exit_code": 0, "output": ""}
        if text.startswith("printf '%s'"):
            # base64 chunk append
            parts = text.split("'")
            b64_chunk = parts[3]
            target = parts[5]
            self.files[target] = self.files.get(target, b"") + b64_chunk.encode("ascii")
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox base64 -d "):
            import base64
            parts = text.split("'")
            src, dst = parts[1], parts[3]
            self.files[dst] = base64.b64decode(self.files[src])
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox wc -c < "):
            p = text.split("'")[1]
            return {"exit_code": 0, "output": str(len(self.files[p])) + "\n"}
        if text.startswith("busybox sha256sum "):
            p = text.split("'")[1]
            return {"exit_code": 0, "output": f"{hashlib.sha256(self.files[p]).hexdigest()}  {p}\n"}
        if text.startswith("busybox chmod 700 "):
            return {"exit_code": 0, "output": ""}
        if "read_page.elf " in text:
            idx = int(text.split()[-1])
            if self.fail_page == idx:
                return {"exit_code": 7, "output": "SIGBUS"}
            cnt = self.page_reads.get(idx, 0)
            self.page_reads[idx] = cnt + 1
            page = bytearray(self.rom[idx * 4096 : (idx + 1) * 4096])
            if self.flip_pass2 and cnt >= 1 and idx == 0:
                page[0] ^= 0xFF
            return {"exit_code": 0, "output": bytes(page).hex() + "\n"}
        if text.startswith("busybox rm -f "):
            for tok in text.removeprefix("busybox rm -f ").split():
                self.files.pop(tok.strip("'"), None)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox rmdir "):
            self.dirs.discard(text.split("'")[1])
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox ls -ld "):
            d = text.split("'")[1]
            return {"exit_code": 0 if d in self.dirs else 1, "output": ""}
        raise AssertionError("Unexpected command: " + text)


class BootromDumpTests(unittest.TestCase):
    def test_two_pass_dump_and_cleanup(self):
        cam = FakeBootromCamera(allow_filecontrol_write=True)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            res = bootrom_dump.run_bootrom_dump(cam, out, pages=6, passes=2)
            self.assertTrue(res["completed"])
            self.assertTrue(res["two_pass_match"])
            self.assertTrue(res["helper_removed"])
            self.assertEqual((out / "dump.bin").read_bytes(), cam.rom)
            self.assertTrue(verify.verify_sums(out / "SHA256SUMS"))
            self.assertEqual(cam.dirs, {"/tmp_bt"})

    def test_base64_fallback_upload(self):
        cam = FakeBootromCamera(allow_filecontrol_write=False)
        with tempfile.TemporaryDirectory() as tmp:
            res = bootrom_dump.run_bootrom_dump(cam, Path(tmp), pages=2, passes=1)
            self.assertTrue(res["completed"])
            self.assertEqual(res["helper_upload"]["method"], "base64")
            self.assertTrue(res["helper_removed"])

    def test_page0_failure_stops_and_cleans_up(self):
        cam = FakeBootromCamera(fail_page=0)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "page 0 failed"):
                bootrom_dump.run_bootrom_dump(cam, Path(tmp), pages=6, passes=2)
            self.assertEqual(cam.dirs, {"/tmp_bt"})

    def test_pass_mismatch_aborts(self):
        cam = FakeBootromCamera(flip_pass2=True)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "differ"):
                bootrom_dump.run_bootrom_dump(cam, Path(tmp), pages=6, passes=2)


if __name__ == "__main__":
    unittest.main()
