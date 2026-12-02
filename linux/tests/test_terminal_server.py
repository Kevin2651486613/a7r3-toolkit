import json
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_terminal_client as client
import a7r3_terminal_server as server


class FakeSessionCamera:
    def __init__(self):
        self.dev = self
        self.hasp_read = False
        self.term_states = []
        self.props = {0x01070B2C: b"\x02"}
        self.files = {}
        self.dirs = {"/tmp_bt"}
        blk0 = bytearray(4096)
        blk0[0:8] = b"642800.1"
        struct.pack_into(">I", blk0, 8, 2)
        struct.pack_into(">IIII", blk0, 0x20, 65536, 1048576, 1, 0)
        struct.pack_into(">IIII", blk0, 0x30, 0, 0, 0, 0)
        self.nflasha = bytes(blk0) + b"\x11" * (1048576 - 4096)
        self.b0 = b"\x22" * 131072

    def readHasp(self):
        self.hasp_read = True

    def readTerminal(self):
        return b""

    def setTerminalEnable(self, flag):
        self.term_states.append(bool(flag))

    def readBackup(self, key):
        return self.props[key]

    def _session_read(self, path, sink=None):
        if path == "/version.txt":
            data = b"37113_08.2019110603\n"
        elif path in self.files:
            data = self.files[path]
        else:
            raise RuntimeError("0x10000006")
        if sink is not None:
            sink.write(data)
            return 0, None
        return 0, data

    def _session_write(self, path, data):
        self.files[path] = data

    def _session_command(self, name, text, timeout):
        import hashlib, re

        if text in ("busybox", "busybox --list"):
            return {"exit_code": 0, "output": "Currently defined functions:\n\tcat, dd, mkdir, rmdir, rm, wc, sha256sum, chmod, ls, uname, df\n"}
        if text == "busybox cat /proc/version":
            return {"exit_code": 0, "output": "Linux version 3.0.27_nl-rt106+\n"}
        if text == "busybox uname -a":
            return {"exit_code": 0, "output": "Linux (none) 3.0.27_nl-rt106+ armv7l\n"}
        if text == "busybox cat /proc/mounts":
            return {"exit_code": 0, "output": "tmpfs /tmp_bt tmpfs rw,size=16m 0 0\n"}
        if text == "busybox cat /proc/meminfo":
            return {"exit_code": 0, "output": "MemFree: 200000 kB\nBuffers: 10000 kB\nCached: 50000 kB\nShmem: 1000 kB\n"}
        if text == "busybox cat /proc/self/status":
            return {"exit_code": 0, "output": "Name:\tbusybox\nUid:\t0\t0\t0\t0\n"}
        if text == "busybox cat /proc/partitions":
            return {"exit_code": 0, "output": "major minor  #blocks  name\n 179 0 1024 nflasha\n 179 32 128 nflashaB0\n"}
        if text.startswith("busybox ls -l /dev/"):
            return {"exit_code": 0, "output": "/dev/nflasha\n/dev/nflashaB0\n"}
        if "for p in /sys/class/block/" in text:
            return {
                "exit_code": 0,
                "output": (
                    "DEVICE:/sys/class/block/nflasha\nFIELD:dev\n179:0\nFIELD:size\n2048\nFIELD:start\n0\nFIELD:ro\n0\n"
                    "DEVICE:/sys/class/block/nflashaB0\nFIELD:dev\n179:32\nFIELD:size\n256\nFIELD:start\n\nFIELD:ro\n0\n"
                ),
            }
        if "for p in /sys/class/block/nflasha/device" in text:
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox df -k"):
            return {"exit_code": 0, "output": "Filesystem 1K-blocks Used Available Use% Mounted on\ntmpfs 16384 0 16384 0% /tmp_bt\n"}
        if text.startswith("busybox mkdir -m 700 "):
            self.dirs.add(text.split()[-1].strip("'"))
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox dd "):
            m = re.search(r"if=(\S+)\s+of=(\S+)\s+bs=(\d+)(?:\s+skip=(\d+))?\s+count=(\d+)", text)
            src_name, dst, bs, skip, cnt = m[1], m[2], int(m[3]), int(m[4] or 0), int(m[5])
            src = self.nflasha if src_name == "/dev/nflasha" else self.b0
            blob = src[skip * bs : (skip + cnt) * bs]
            self.files[dst] = blob
            return {"exit_code": 0, "output": f"{hashlib.sha256(blob).hexdigest()}  {dst}\n"}
        if text.startswith("busybox wc -c < "):
            return {"exit_code": 0, "output": f"{len(self.files[text.split(chr(39))[1]])}\n"}
        if text.startswith("busybox sha256sum "):
            p = text.split("'")[1]
            return {"exit_code": 0, "output": f"{hashlib.sha256(self.files[p]).hexdigest()}  {p}\n"}
        if text.startswith("busybox chmod "):
            return {"exit_code": 0, "output": ""}
        if "read_page.elf " in text:
            idx = int(text.split()[-1])
            return {"exit_code": 0, "output": (bytes([idx]) * 4096).hex() + "\n"}
        if text.startswith("busybox rm -f "):
            for tok in text.removeprefix("busybox rm -f ").split():
                self.files.pop(tok.strip("'"), None)
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox rmdir "):
            self.dirs.discard(text.split()[-1].strip("'"))
            return {"exit_code": 0, "output": ""}
        if text.startswith("busybox ls -ld "):
            d = text.split("'")[1]
            return {"exit_code": 0 if d in self.dirs else 1, "output": ""}
        if text == "echo hello":
            return {"exit_code": 0, "output": "hello\n"}
        raise AssertionError("Unexpected command: " + text)


class TerminalServerTests(unittest.TestCase):
    def test_self_test_and_bom_request_file(self):
        server.self_test()
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "req.json"
            req.write_text('\ufeff{"action": "preflight"}', encoding="utf-8")
            self.assertEqual(client.load_request(request_file=req), {"action": "preflight"})

    def test_full_single_session_queue_dispatch(self):
        cam = FakeSessionCamera()
        with tempfile.TemporaryDirectory() as tmp:
            session = server.prepare_session(Path(tmp) / "s1")
            err = []

            def run_srv():
                try:
                    server.serve(
                        session,
                        write_mode=False,
                        allow_module_ops=False,
                        driver="libusb",
                        authorized_exec=True,
                        connector=lambda cb: cb(cam),
                    )
                except Exception as exc:
                    err.append(exc)

            t = threading.Thread(target=run_srv, daemon=True)
            t.start()

            for _ in range(40):
                if client.read_state(session).get("state") == "ready":
                    break
                import time
                time.sleep(0.05)
            self.assertEqual(client.read_state(session).get("state"), "ready")

            r_pre = client.submit(session, {"action": "preflight"})
            self.assertEqual(r_pre["version_text"], "37113_08.2019110603")

            r_emmc = client.submit(session, {"action": "emmc-info"})
            self.assertEqual(r_emmc["regions"], {"nflasha": 1048576, "nflashaB0": 131072})

            r_sdm2 = client.submit(session, {"action": "sdm2-probe"})
            self.assertTrue(r_sdm2["parsed"]["has_sdm2"])
            self.assertEqual(r_sdm2["parsed"]["zero_size_slots"], ["nflasha2"])

            r_bp = client.submit(session, {"action": "backup-read", "id": "0x01070b2c"})
            self.assertEqual(r_bp["value"], "02")

            r_br = client.submit(session, {"action": "bootrom-dump", "pages": 2, "passes": 2})
            self.assertTrue(r_br["completed"])
            self.assertTrue(r_br["two_pass_match"])
            self.assertTrue(r_br["helper_removed"])

            r_raw = client.submit(session, {"action": "raw-backup", "passes": 2, "mode": "tmpfs", "chunk_kib": 512})
            self.assertTrue(r_raw["completed"])

            r_sh = client.submit(session, {"action": "shell", "command": "echo hello"})
            self.assertEqual(r_sh["output"], "hello\n")

            r_ref = client.submit(session, {"action": "shell", "command": "rm /tmp/x"})
            self.assertIn("refused", r_ref)

            r_close = client.submit(session, {"action": "close"})
            self.assertTrue(r_close["accepted"])
            t.join(timeout=5.0)
            self.assertEqual(err, [])
            st = client.read_state(session)
            self.assertEqual(st["state"], "closed")
            self.assertTrue(st["terminal_closed"])
            self.assertTrue(st["stop_senser_skipped"])


if __name__ == "__main__":
    unittest.main()
