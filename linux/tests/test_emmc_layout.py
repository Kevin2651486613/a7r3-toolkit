import struct
import sys
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_emmc_layout as emmc


class EmmcLayoutTests(unittest.TestCase):
    def _sample_proc_and_sysfs(self):
        proc = "\n".join([
            "major minor  #blocks  name",
            " 179        0    1908736 nflasha",
            " 179        1       8128 nflasha1",
            " 179        2      20480 nflasha2",
            " 179        3      49152 nflasha3",
            " 179        7       8192 nflasha7",
            " 179       10      12288 nflasha10",
            " 179       15     307200 nflasha15",
            " 179       32       4096 nflashaB0",
            " 179       64       4096 nflashaB1",
        ])
        entries = [
            ("nflasha", "179:0", 1908736 * 2, "0", "0"),
            ("nflasha1", "179:1", 8128 * 2, "128", "0"),
            ("nflasha2", "179:2", 20480 * 2, "16384", "0"),
            ("nflasha3", "179:3", 49152 * 2, "57344", "0"),
            ("nflasha7", "179:7", 8192 * 2, "319488", "0"),
            ("nflasha10", "179:10", 12288 * 2, "374784", "0"),
            ("nflasha15", "179:15", 307200 * 2, "1531904", "1"),
            ("nflashaB0", "179:32", 4096 * 2, "", "0"),
            ("nflashaB1", "179:64", 4096 * 2, "", "0"),
        ]
        sysfs_lines = []
        for name, dev, size_sec, start_sec, ro in entries:
            sysfs_lines.append(f"DEVICE:/sys/class/block/{name}")
            sysfs_lines.append(f"FIELD:dev\n{dev}")
            sysfs_lines.append(f"FIELD:size\n{size_sec}")
            sysfs_lines.append("FIELD:start")
            if start_sec:
                sysfs_lines.append(start_sec)
            sysfs_lines.append(f"FIELD:ro\n{ro}")
        return proc, "\n".join(sysfs_lines)

    def test_valid_a7r3_layout(self):
        proc, sysfs = self._sample_proc_and_sysfs()
        regions = emmc.validate(proc, sysfs)
        self.assertEqual(regions, {
            "nflasha": 1908736 * 1024,
            "nflashaB0": 4096 * 1024,
            "nflashaB1": 4096 * 1024,
        })

    def test_rejects_capacity_mismatch(self):
        proc, sysfs = self._sample_proc_and_sysfs()
        bad_proc = proc.replace("1908736 nflasha", "1908732 nflasha")
        with self.assertRaisesRegex(ValueError, "capacity mismatch"):
            emmc.validate(bad_proc, sysfs)

    def test_rejects_out_of_bounds_partition(self):
        proc, sysfs = self._sample_proc_and_sysfs()
        bad_sysfs = sysfs.replace("1531904", "4000000")
        with self.assertRaisesRegex(ValueError, "extends beyond"):
            emmc.validate(proc, bad_sysfs)

    def test_sdm2_block0_with_zero_slots(self):
        buf = bytearray(512)
        buf[0:8] = b"642800.1"
        struct.pack_into(">I", buf, 8, 4)
        # slot 1, slot 2 empty, slot 3, slot 4
        struct.pack_into(">IIII", buf, 0x20 + 0 * 16, 65536, 8323072, 1, 0)
        struct.pack_into(">IIII", buf, 0x20 + 1 * 16, 0, 0, 0, 0)
        struct.pack_into(">IIII", buf, 0x20 + 2 * 16, 8388608, 20971520, 1, 0)
        struct.pack_into(">IIII", buf, 0x20 + 3 * 16, 29360128, 50331648, 1, 0)
        parsed = emmc.parse_sdm2_block0(bytes(buf))
        self.assertTrue(parsed["has_sdm2"])
        self.assertEqual(parsed["sdm2_endian"], "big")
        self.assertEqual(parsed["entry_count"], 4)
        self.assertEqual(parsed["zero_size_slots"], ["nflasha2"])
        self.assertTrue(parsed["monotonic_nonempty"])

    def test_sdm2_block0_le_word_signature(self):
        buf = bytearray(512)
        struct.pack_into("<II", buf, 0, 0x36343238, 0x30302E31)
        struct.pack_into("<I", buf, 8, 2)
        struct.pack_into("<IIII", buf, 0x20, 65536, 8323072, 1, 0xFFFFFFFF)
        struct.pack_into("<IIII", buf, 0x30, 0, 0, 0, 0)
        parsed = emmc.parse_sdm2_block0(bytes(buf))
        self.assertTrue(parsed["has_sdm2"])
        self.assertEqual(parsed["sdm2_endian"], "little")
        self.assertEqual(parsed["version"], "642800.1")
        self.assertEqual(parsed["zero_size_slots"], ["nflasha2"])


if __name__ == "__main__":
    unittest.main()
