import sys
import unittest
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent / "host"
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))

import a7r3_senser as senser


class FakeDriver:
    def __init__(self, pid=0x0336):
        self.pid = pid
        self.writes = []
        self.reads = []
        self.read_requests = []

    def getId(self):
        return (0x054C, self.pid)

    def reset(self):
        pass

    def write(self, data):
        self.writes.append(bytes(data))

    def read(self, length):
        self.read_requests.append(length)
        if not self.reads:
            raise AssertionError(f"Unexpected extra USB read of {length} bytes")
        chunk = self.reads.pop(0)
        if len(chunk) > length:
            raise AssertionError(f"Queued packet {len(chunk)} exceeds read size {length}")
        return chunk


class SenserTransportTests(unittest.TestCase):
    def _pack_reply(self, dev, pfunc, seq, size, response=1):
        return dev.SenserPacketHeader.pack(
            size=size,
            pFunc=pfunc,
            sequence=seq,
            version=0,
            miconType=0,
            offsetType=0,
            response=response,
        )

    def test_exact_32k_multiple_no_extra_read(self):
        drv = FakeDriver(0x0336)
        dev = senser.LengthDelimitedSenserDevice(drv)
        payload = b"\xAA" * 32768
        drv.reads = [b"", self._pack_reply(dev, 0xFF01, dev._sequence, len(payload)), payload]

        resp, data = dev.sendSenserPacket(0xFF01, b"REQ")
        self.assertEqual(resp, 1)
        self.assertEqual(data, payload)
        self.assertEqual(drv.reads, [])
        self.assertEqual(dev._sequence, 2)

    def test_sequence_rollover_16bit(self):
        drv = FakeDriver(0x0336)
        dev = senser.LengthDelimitedSenserDevice(drv)
        dev._sequence = 0xFFFF
        drv.reads = [self._pack_reply(dev, 0x10, 0xFFFF, 2), b"OK"]

        resp, data = dev.sendSenserPacket(0x10, b"PING")
        self.assertEqual((resp, data), (1, b"OK"))
        self.assertEqual(dev._sequence, 0)

    def test_mismatch_latches_failed(self):
        drv = FakeDriver(0x0336)
        dev = senser.LengthDelimitedSenserDevice(drv)
        drv.reads = [self._pack_reply(dev, 0xFF02, dev._sequence, 1), b"X"]

        with self.assertRaisesRegex(RuntimeError, "Wrong Senser reply"):
            dev.sendSenserPacket(0xFF01, b"REQ")
        self.assertTrue(dev._failed)
        with self.assertRaisesRegex(RuntimeError, "unusable"):
            dev.sendSenserPacket(0xFF01, b"REQ2")

    def test_install_no_super_recursion(self):
        from pmca.commands import usb as pmca_usb

        self.assertTrue(senser.install("length"))
        drv = FakeDriver(0x0336)
        dev = pmca_usb.SonySenserDevice(drv)
        self.assertIsInstance(dev, senser.LengthDelimitedSenserDevice)


if __name__ == "__main__":
    unittest.main()
