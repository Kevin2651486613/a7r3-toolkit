import json
import sys
import tempfile
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_backup_properties as bp


class FakeBackupCamera:
    def __init__(self):
        self.props = {0x01070B2C: b"\x02"}
        self.saved = []

    def readBackup(self, key):
        return self.props[key]

    def writeBackup(self, key, val):
        self.props[key] = val

    def saveBackup(self, subsystem):
        self.saved.append(subsystem)


class BackupPropertyTests(unittest.TestCase):
    def test_read_creates_private_snapshot(self):
        cam = FakeBackupCamera()
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp)
            res = bp.dispatch(cam, {"action": "backup-read", "id": "0x01070b2c"}, session, False)
            self.assertEqual(res["value"], "02")
            snap = json.loads((session / res["snapshot"]).read_text(encoding="utf-8"))
            self.assertEqual(snap["original"], "02")

    def test_write_requires_auth_and_expected_match(self):
        cam = FakeBackupCamera()
        with tempfile.TemporaryDirectory() as tmp:
            session = Path(tmp)
            with self.assertRaisesRegex(ValueError, "owner-authorized-write"):
                bp.dispatch(
                    cam,
                    {"action": "backup-write", "id": "0x01070b2c", "expected": "02", "value": "01"},
                    session,
                    False,
                )
            with self.assertRaisesRegex(ValueError, "mismatch"):
                bp.dispatch(
                    cam,
                    {"action": "backup-write", "id": "0x01070b2c", "expected": "00", "value": "01"},
                    session,
                    True,
                )
            res = bp.dispatch(
                cam,
                {"action": "backup-write", "id": "0x01070b2c", "expected": "02", "value": "01"},
                session,
                True,
            )
            self.assertTrue(res["match"])
            self.assertEqual(cam.saved, [0x0107])


if __name__ == "__main__":
    unittest.main()
