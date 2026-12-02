"""Length-delimited reading of Sony service (senser) responses.

Sony-PMCA-RE's stock reader (``pmca.usb.sony.SonySenserDevice``) issues an extra
512-byte read after every 32 KiB response chunk whose length is a multiple of
512 and discards whatever comes back.  On Windows with libusb-win32, that extra
read can block when the camera ends the chunk with an empty transfer.

This transport reads exactly the length declared in each response header, skips
zero-length transfers, wraps the 16-bit sequence counter at ``0xFFFF`` for long
sessions, and rejects any reply whose sequence number or function code does not
match the request.  A failed exchange latches ``_failed = True`` so a
desynchronised stream is never reused.
"""
from __future__ import annotations

import os
import sys
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

from pmca.usb.sony import SonySenserDevice as StockSenserDevice

CHOICES = ("auto", "stock", "length")


class LengthDelimitedSenserDevice(StockSenserDevice):
    """Read the declared response length; never discard a trailing packet."""

    def __init__(self, driver):
        super().__init__(driver)
        self._failed = False

    def _read_nonempty(self, length: int) -> bytes:
        """Return between 1 and ``length`` bytes, ignoring empty transfers."""
        while True:
            data = self.driver.read(length)
            if data:
                return data

    def _read_all(self, length: int) -> bytes:
        parts, done = [], 0
        while done < length:
            data = self._read_nonempty(length - done)
            if len(data) > length - done:
                raise RuntimeError("Senser reply exceeds the requested length")
            parts.append(data)
            done += len(data)
        return b"".join(parts)

    def sendSenserPacket(self, pFunc, data, oData=None):
        if self._failed:
            raise RuntimeError("Senser channel unusable after a failed exchange")
        try:
            return self._exchange(pFunc, data, oData)
        except BaseException:
            self._failed = True
            raise

    def _exchange(self, pFunc, data, oData):
        while data != b"":
            header = self.SenserPacketHeader.pack(
                size=len(data), pFunc=pFunc, sequence=self._sequence,
                version=0, miconType=0, offsetType=0, response=0)
            self.driver.write(header + data[:self.SenserMaxSize])
            data = data[self.SenserMaxSize:]

        out = BytesIO() if oData is None else oData
        # 0x0336 is the service-mode endpoint: replies are not padded to 512
        # bytes there, so the header arrives alone.
        min_size = 0 if self.driver.getId()[1] == 0x0336 else self.SenserMinSize
        while True:
            padding = max(min_size - self.SenserPacketHeader.size, 0)
            want = self.SenserPacketHeader.size + padding
            head = self._read_nonempty(want)
            if len(head) < want:
                raise RuntimeError("Short Senser header: %d of %d bytes" % (len(head), want))
            reply = self.SenserPacketHeader.unpack(head)
            if reply.sequence != self._sequence or reply.pFunc != pFunc:
                raise RuntimeError(
                    "Wrong Senser reply: expected sequence %d/function %#x, "
                    "got %d/%#x" % (self._sequence, pFunc, reply.sequence, reply.pFunc))
            out.write(head[self.SenserPacketHeader.size:])
            done = padding
            data_len = min(reply.size, self.SenserMaxSize)
            chunk = self.SenserChunkSize - min_size
            while done < data_len:
                take = min(data_len - done, chunk)
                out.write(self._read_all(take))
                done += take
                chunk = self.SenserChunkSize
            if reply.size <= self.SenserMaxSize:
                break
        self._sequence = (self._sequence + 1) & 0xFFFF
        return reply.response, out.getvalue() if oData is None else None


def choice(value: str | None = None) -> str:
    """Resolve ``auto``/``stock``/``length`` without touching the driver."""
    selected = (value or os.environ.get("A7R3_SENSER_FRAMING") or "auto").strip().lower()
    if selected not in CHOICES:
        raise ValueError("A7R3_SENSER_FRAMING must be one of: " + ", ".join(CHOICES))
    if selected == "auto":
        return "length" if os.name == "nt" else "stock"
    return selected


def install(value: str | None = None) -> bool:
    """Select the reader for PMCA camera factories; return True if patched.

    Only ``pmca.commands.usb.SonySenserDevice`` is replaced.  ``pmca.usb.sony``
    uses Python-2 style ``super(SonySenserDevice, self)`` which resolves the
    global ``SonySenserDevice`` symbol in ``pmca.usb.sony``; overwriting it
    there would cause infinite recursion in ``__init__``.
    """
    from pmca.commands import usb as pmca_usb

    target = StockSenserDevice if choice(value) == "stock" else LengthDelimitedSenserDevice
    patched = target is LengthDelimitedSenserDevice
    pmca_usb.SonySenserDevice = target
    return patched
