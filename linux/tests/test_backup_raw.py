import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_backup_raw as backup_raw
import a7r3_verify as verify


class FakeBackupCamera:
    def __init__(self, images, *, hash_algo="sha256", tmpbt_size="16m", corrupt_chunk=False):
        self.images = {k: bytearray(v) for k, v in images.items()}
        self.hash_algo = hash_algo
        self.tmpbt_size = tmpbt_size
        self.corrupt_chunk = corrupt_chunk
        self.files = {}
        self.mounts = {"/tmp_bt": ("tmpfs", f"rw,size={tmpbt_size}")}
        self.dirs = {"/tmp_bt"}
        self.dev = self
        self.pass_counter = 0

    def _run_cmd(self, name, text, timeout):
        if text in ("busybox", "busybox --list"):
            applets = ["cat", "dd", "mkdir", "rmdir", "rm", "mount", "umount", "ls", "wc", "df"]
            if self.hash_algo:
                applets.append(self.hash_algo + "sum")
            return {"exit_code": 0, "output": "Currently defined functions:\n\t" + ", ".join(applets) + "\n"}
        if text == "busybox cat /proc/mounts":
            lines = [f"{'a7rbuf' if mp != '/tmp_bt' else 'tmpfs'} {mp} {fs} {opts} 0 0" for mp, (fs, opts) in self.mounts.items()]
            return {"exit_code": 0, "output": "\n".join(lines) + "\n"}
        if text == "busybox cat /proc/meminfo":
            return {"exit_code": 0, "output": "MemFree: 200000 kB\nBuffers: 10000 kB\nCached: 50000 kB\nShmem: 1000 kB\n"}
        if text.startswith("busybox df -k"):
            sz = 1024 if self.tmpbt_size == "1m" else 16384
            return {"exit_code": 0, "output": f"Filesystem 1K-blocks Used Available Use% Mounted on\ntmpfs {sz} 0 {sz} 0% /tmp_bt\n"}
        if text == "busybox cat /proc/partitions":
            lines = ["major minor  #blocks  name"]
            for idx, (name, blob) in enumerate(self.images.items()):
                lines.append(f" 179 {idx * 16:3d} {len(blob) // 1024:10d} {name}")
            return {"exit_code": 0, "output": "\n".join(lines) + "\n"}
        if "for p in /sys/class/block/" in text:
            out = []
            for idx, (name, blob) in enumerate(self.images.items()):
                out.append(f"DEVICE:/sys/class/block/{name}")
                out.append(f"FIELD:dev\n179:{idx * 16}")
                out.append(f"FIELD:size\n{len(blob) // 512}")
                out.append("FIELD:start\n0" if name == "nflasha" else "FIELD:start")
                out.append("FIELD:ro\n0")
            return {"exit_code": 0, "output": "\n".join(out) + "\n"}
        if text.startswith("busybox mkdir -m 700 "):
            d = text.split()[-1]
            self.dirs.add(d)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox mount -t tmpfs "):
            mp = text.split()[-1]
            self.mounts[mp] = ("tmpfs", "rw,size=16m,mode=700")
            return {"exit_code": 0, "output": ""}
        if "busybox umount " in text:
            mp = text.split()[-1]
            self.mounts.pop(mp, None)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox rmdir "):
            d = text.split()[-1]
            self.dirs.discard(d)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox rm -f "):
            for target in text.removeprefix("busybox rm -f ").split():
                self.files.pop(target, None)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox ls -ld "):
            d = text.split()[3]
            return {"exit_code": 0 if d in self.dirs else 1, "output": d if d in self.dirs else ""}
        if text.startswith("busybox dd "):
            m = re.search(r"if=(\S+)\s+of=(\S+)\s+bs=(\d+)\s+skip=(\d+)\s+count=(\d+)", text)
            src, dst, bs, skip, cnt = m[1].removeprefix("/dev/"), m[2], int(m[3]), int(m[4]), int(m[5])
            data = bytes(self.images[src][skip * bs : (skip + cnt) * bs])
            self.files[dst] = data
            digest = hashlib.sha256(data).hexdigest() if self.hash_algo == "sha256" else hashlib.md5(data).hexdigest()
            if self.corrupt_chunk:
                self.files[dst] = b"\xff" * len(data)
            return {"exit_code": 0, "output": f"{digest}  {dst}\n"}
        raise AssertionError("Unexpected command: " + text)

    def _session_command(self, name, text, timeout):
        return self._run_cmd(name, text, timeout)

    def _session_read(self, path, sink=None):
        if path == "/version.txt":
            data = b"37113_08.2019110603\n"
        elif path.startswith("/dev/"):
            data = bytes(self.images[path.removeprefix("/dev/")])
        elif path in self.files:
            data = self.files[path]
        else:
            raise RuntimeError("0x10000006 file not found: " + path)
        if sink is not None:
            sink.write(data)
            return 0, None
        return 0, data


class BackupRawTests(unittest.TestCase):
    def setUp(self):
        self.images = {
            "nflasha": (b"A" * 1048576) + (b"B" * 1048576),
            "nflashaB0": b"0" * 262144,
            "nflashaB1": b"1" * 262144,
        }

    def test_tmpfs_dedicated_mount_md5_and_verify(self):
        cam = FakeBackupCamera(self.images, hash_algo="md5", tmpbt_size="1m")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            res = backup_raw.run_backup(cam, out, passes=2, mode="tmpfs", chunk_kib=1024)
            self.assertTrue(res["completed"])
            self.assertTrue(res["staging"]["dedicated_tmpfs"])
            self.assertTrue(res["staging"]["staging_removed"])
            self.assertEqual(list(cam.mounts.keys()), ["/tmp_bt"])
            self.assertEqual(cam.dirs, {"/tmp_bt"})
            self.assertTrue(verify.verify_manifest(out / "manifest.json"))
            self.assertTrue(verify.verify_sums(out / "SHA256SUMS"))

            layout = out / "layout.tsv"
            layout.write_text("nflasha1 0 1048576\nnflasha2 1048576 1048576\n", encoding="utf-8")
            self.assertTrue(
                verify.verify_slices(out / "nflasha.read1.bin", out / "nflasha.read2.bin", layout, out / "slices.json", True)
            )

    def test_filecontrol_mode_and_boot_mismatch_abort(self):
        cam = FakeBackupCamera(self.images)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            res = backup_raw.run_backup(cam, out, passes=2, mode="filecontrol")
            self.assertTrue(res["completed"])
            self.assertTrue(verify.verify_manifest(out / "manifest.json"))

        cam_bad = FakeBackupCamera(self.images)
        orig_read = cam_bad._session_read

        def mutating_read(path, sink=None):
            if path == "/dev/nflashaB0" and cam_bad.pass_counter == 1:
                cam_bad.images["nflashaB0"][0] ^= 0xFF
            if path == "/dev/nflashaB0":
                cam_bad.pass_counter += 1
            return orig_read(path, sink)

        cam_bad._session_read = mutating_read
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "Boot-area double read mismatch"):
                backup_raw.run_backup(cam_bad, Path(tmp), passes=2, mode="filecontrol")

    def test_chunk_hash_mismatch_and_cancellation(self):
        cam_corrupt = FakeBackupCamera(self.images, corrupt_chunk=True)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                backup_raw.run_backup(cam_corrupt, Path(tmp), passes=1, mode="tmpfs", chunk_kib=1024)
            self.assertEqual(cam_corrupt.dirs, {"/tmp_bt"})

        cam_cancel = FakeBackupCamera(self.images)
        calls = 0

        def cancel_after_one():
            nonlocal calls
            calls += 1
            return calls > 1

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            res = backup_raw.run_backup(cam_cancel, out, passes=1, mode="tmpfs", chunk_kib=1024, cancelled=cancel_after_one)
            self.assertTrue(res.get("cancelled"))
            self.assertFalse(res.get("completed"))
            self.assertTrue((out / "nflasha.read1.bin.part").is_file())
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(manifest["cancelled"])
            self.assertEqual(manifest["reads"][0]["partial_file"], "nflasha.read1.bin.part")


if __name__ == "__main__":
    unittest.main()
