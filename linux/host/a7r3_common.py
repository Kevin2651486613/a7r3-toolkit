#!/usr/bin/env python3
"""Shared helpers for the Sony A7R3 (ILCE-7RM3 v3.10) service-mode toolkit.

USB service-mode transport is provided by the vendored MIT Sony-PMCA-RE subset
under ``linux/vendor/pmca`` together with length-delimited Windows Senser
framing in ``a7r3_senser.py``.
"""
from __future__ import annotations

import ctypes.util
import os
import re
import secrets
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

EXPECTED_MODEL = "ILCE-7RM3"
EXPECTED_VERSION = b"37113_08.2019110603"
MSC_PID = 0x0BFF
SENSER_PIDS = (0x0336, 0x02A9)

FILE_CONTROL = 0xFF01
FILE_CONTROL_WRITE = 1
FILE_CONTROL_READ = 2
FILE_CONTROL_DELETE = 3
TERMINAL_OUTPUT_LIMIT = 512 * 1024
_TERMINAL_WRITE_CHUNK = 48


def _patch_libusb() -> None:
    """Point PyUSB at a host libusb DLL/dylib when explicit env overrides are set.

    LIBUSB_PATH selects libusb 1.0; LIBUSB0_PATH selects libusb-win32 0.1.
    The libusb-package wheel's libusb 1.0 is opt-in (A7R3_LIBUSB1=1) so cameras
    bound to libusb-win32 (libusb0) do not disappear on Windows.
    """
    candidates = []
    if os.name == "nt" and os.environ.get("A7R3_LIBUSB1") == "1":
        try:
            import libusb_package

            candidates.append(libusb_package.find_library("libusb-1.0"))
        except ImportError:
            pass
    explicit = os.environ.get("LIBUSB_PATH")
    if explicit:
        candidates.append(explicit)
    candidates += [
        "/opt/homebrew/opt/libusb/lib/libusb-1.0.dylib",
        "/usr/local/opt/libusb/lib/libusb-1.0.dylib",
    ]
    path = next((c for c in candidates if c and Path(c).is_file()), None)
    legacy = os.environ.get("LIBUSB0_PATH")
    legacy = legacy if legacy and Path(legacy).is_file() else None
    if path is None and legacy is None:
        return

    original = ctypes.util.find_library

    def find_library(name: str):
        base = name.removesuffix(".dll")
        if base in ("usb-1.0", "libusb-1.0", "usb") and path is not None:
            return path
        if base in ("usb-0.1", "libusb0", "usb") and legacy is not None:
            return legacy
        return original(name)

    ctypes.util.find_library = find_library


_patch_libusb()


def open_usb_drivers(driver: str = "libusb"):
    """Open PMCA USB driver contexts across Windows, macOS, and Linux."""
    from pmca.commands.usb import UsbDriverList, importDriver
    from pmca.usb.driver.generic import libusb as pmca_libusb

    if sys.platform == "win32" and driver == "libusb":
        contexts = []
        try:
            from pmca.usb.driver.windows.msc import MscContext as WinMscContext

            contexts.append(WinMscContext())
        except Exception:
            pass
        contexts.extend(
            [
                pmca_libusb.MscContext(),
                pmca_libusb.MtpContext(),
                pmca_libusb.VendorSpecificContext(),
            ]
        )
        print("Using drivers " + ", ".join(c.name for c in contexts), flush=True)
        return UsbDriverList(*contexts)
    return importDriver(None if driver == "native" else driver)


def _check_msc_model(dev, force_model: bool) -> str | None:
    from pmca.usb.sony import SonyExtCmdCamera

    try:
        info = SonyExtCmdCamera(dev).getCameraInfo()
        model_name = (info.modelName or "").strip()
    except Exception as exc:
        if force_model:
            print(f"[!] Unable to read MSC model info ({exc}); continuing under --force-model", flush=True)
            return None
        raise RuntimeError(
            f"Failed to read camera model in MSC mode ({exc}). "
            f"Pass --force-model only if you have confirmed this is {EXPECTED_MODEL}."
        ) from exc
    if EXPECTED_MODEL not in model_name.upper() and not force_model:
        raise RuntimeError(
            f"Camera model mismatch: expected {EXPECTED_MODEL!r}, got {model_name!r}"
        )
    return model_name


def _verify_senser_model(camera, force_model: bool) -> None:
    if force_model:
        return
    check_version(camera)


def connect(
    complete,
    driver: str = "libusb",
    auto_driver: bool = False,
    skip_stop_senser: bool = True,
    force_model: bool = False,
) -> None:
    """Open one authenticated A7R3 service session and call ``complete(camera)``.

    Handles both Mass Storage (``054C:0BFF`` -> Senser switch) and an already
    active Service Mode device (``054C:0336`` / ``054C:02A9``).  By default
    ``SonySenserAuthDevice.stop()`` is skipped on A7R3 because stopping Senser
    can hang the service daemon on v3.10.
    """
    import a7r3_senser

    if a7r3_senser.install():
        print("Service reply framing: length-delimited", flush=True)

    try:
        from pmca.commands.usb import SonySenserDevice, getDevice, listDevices
        from pmca.usb.sony import (
            SonyMscExtCmdDevice,
            SonyMtpExtCmdDevice,
            SonySenserAuthDevice,
            SonySenserCamera,
        )
    except ImportError as exc:
        raise SystemExit(
            "Vendored PMCA or its dependencies are unavailable. Install pyusb and "
            "pycryptodomex (pip install -r requirements.txt). Missing import: " + str(exc)
        ) from exc

    if skip_stop_senser:
        SonySenserAuthDevice.stop = lambda self: None

    on_wait_senser = None
    if auto_driver and sys.platform == "win32":
        import a7r3_win_driver

        seen_pids: set[int] = set()
        a7r3_win_driver.ensure_camera_driver_for_entry()
        on_wait_senser = lambda: a7r3_win_driver.ensure_service_mode_driver_ready(seen_pids)

    with open_usb_drivers(driver) as drv_list:
        dev = getDevice(drv_list)
        if not dev:
            raise RuntimeError("No Sony USB device found. Connect camera in Mass Storage mode.")
        if isinstance(dev, SonyMtpExtCmdDevice):
            raise RuntimeError(
                "Camera is in MTP mode; change MENU -> Setup -> USB Connection to Mass Storage."
            )

        senser_dev = None
        if isinstance(dev, SonySenserDevice):
            # Probe readHasp() first; a second authenticate() fails on an active session.
            already_authed = False
            try:
                SonySenserCamera(dev).readHasp()
                already_authed = True
                print("[+] Senser session already authenticated; reusing without re-auth.", flush=True)
            except Exception:
                if hasattr(dev, "_failed"):
                    dev._failed = False
            if not already_authed:
                auth = SonySenserAuthDevice(dev.driver)
                auth.start()
                auth.authenticate()
            senser_dev = dev
        elif isinstance(dev, SonyMscExtCmdDevice):
            if not hasattr(dev.driver, "vendorRequestOut"):
                raise RuntimeError(
                    "Sony Mass Storage interface is using native USBSTOR instead of libusb-win32. "
                    "Bind libusb0 via a7r3_win_driver.py install-msc or run with --auto-driver."
                )
            model_name = _check_msc_model(dev, force_model)
            if model_name:
                print(f"Camera model (MSC): {model_name}", flush=True)
            auth = SonySenserAuthDevice(dev.driver)
            auth.start()
            auth.authenticate()

            deadline = time.monotonic() + 25.0
            attempt = 0
            while time.monotonic() < deadline:
                time.sleep(0.5)
                attempt += 1
                if callable(on_wait_senser) and attempt >= 3:
                    if on_wait_senser():
                        deadline = max(deadline, time.monotonic() + 10.0)
                try:
                    found = [d for d in listDevices(drv_list, True) if isinstance(d, SonySenserDevice)]
                    if len(found) == 1:
                        senser_dev = found[0]
                        break
                except Exception as exc:
                    if attempt == 1 or attempt % 10 == 0:
                        print(f"[wait senser] transient probe note: {exc!r}", flush=True)
            if senser_dev is None:
                raise RuntimeError("Timed out waiting 25 s for Service Mode re-enumeration (0336/02A9).")
            senser_auth = SonySenserAuthDevice(senser_dev.driver)
            senser_auth.start()
            senser_auth.authenticate()
        else:
            raise RuntimeError(f"Unsupported Sony USB device state: {type(dev).__name__}")

        camera = SonySenserCamera(senser_dev)
        set_terminal_timeout(camera, 30000)
        _verify_senser_model(camera, force_model)
        complete(camera)


def set_terminal_timeout(camera, milliseconds: int = 30000) -> None:
    """Raise the raw USB timeout for large FileControl reads (best effort)."""
    try:
        camera.dev.driver.backend.dev.default_timeout = milliseconds
    except AttributeError:
        pass


def read_path(camera, path: str, sink=None):
    """Read one path through FileControl READ (pFunc 0xff01)."""
    transport = getattr(camera, "_session_read", None)
    if transport is not None:
        return transport(path, sink)
    name = path.encode("ascii")
    pad = 4 - (len(name) % 4)
    name += b"\0" * pad
    payload = struct.pack("<HH", FILE_CONTROL_READ, len(name)) + name
    return camera.dev.sendSenserPacket(FILE_CONTROL, payload, sink)


def write_path(camera, path: str, data: bytes) -> None:
    """Write one file through FileControl WRITE (pFunc 0xff01)."""
    transport = getattr(camera, "_session_write", None)
    if transport is not None:
        transport(path, data)
        return
    camera.writeFile(path, data)


def delete_path(camera, path: str) -> None:
    """Delete one file through FileControl DELETE (pFunc 0xff01)."""
    transport = getattr(camera, "_session_delete", None)
    if transport is not None:
        transport(path)
        return
    camera.deleteFile(path)


def check_version(camera, expected: bytes = EXPECTED_VERSION) -> bytes:
    """Read /version.txt through FileControl READ and verify the tested baseline."""
    response, data = read_path(camera, "/version.txt")
    if response not in (0, 1):
        raise RuntimeError("FileControl READ failed for /version.txt: %r" % (response,))
    if data.strip() != expected.strip():
        raise RuntimeError(
            "firmware baseline mismatch: expected %r, got %r" % (expected, data)
        )
    return data


def drain(dev, seconds: float) -> bytes:
    """Discard pending terminal output for a fixed interval."""
    deadline = time.monotonic() + seconds
    buf = bytearray()
    while time.monotonic() < deadline:
        chunk = dev.readTerminal()
        if chunk:
            buf.extend(chunk)
        if len(buf) > TERMINAL_OUTPUT_LIMIT:
            raise RuntimeError("unexpected terminal output volume")
    return bytes(buf)


def _write_terminal_chunked(dev, payload: bytes) -> None:
    if len(payload) <= _TERMINAL_WRITE_CHUNK:
        dev.writeTerminal(payload)
        return
    for off in range(0, len(payload), _TERMINAL_WRITE_CHUNK):
        dev.writeTerminal(payload[off : off + _TERMINAL_WRITE_CHUNK])
        if off + _TERMINAL_WRITE_CHUNK < len(payload):
            time.sleep(0.002)


def frame(command_text: str, token: str) -> str:
    """Wrap one shell command with echo-safe begin/done markers (ash-compatible, no printf)."""
    return (
        'echo "__A7_BEGIN_""%s__"; %s; a7_status=$?; echo "__A7_DONE_""%s__:$a7_status"\n'
        % (token, command_text, token)
    )


def parse_frame(raw: bytes, token: str):
    """Return ``(exit_code, text)`` for a completed frame, else ``None``."""
    begin = re.search(rb"(?:^|\n)__A7_BEGIN_" + token.encode() + rb"__\r?\n", raw)
    if not begin:
        return None
    end = re.search(
        rb"__A7_DONE_" + token.encode() + rb"__:(\d+)\r?(?:\n|$)",
        raw[begin.end():],
    )
    if not end:
        return None
    body = raw[begin.end():begin.end() + end.start()]
    return int(end.group(1)), body.decode("utf-8", errors="replace").replace("\r\n", "\n")


def command(dev, name: str, text: str, timeout: float = 30.0) -> dict:
    """Run one command on the service terminal using 48-byte chunked writes."""
    transport = getattr(dev, "_session_command", None)
    if transport is not None:
        return transport(name, text, timeout)
    token = "%s_%s" % (re.sub(r"[^A-Za-z0-9_]", "_", name), secrets.token_hex(4))
    _write_terminal_chunked(dev, frame(text, token).encode("ascii"))
    deadline = time.monotonic() + timeout
    raw = bytearray()
    while time.monotonic() < deadline:
        chunk = dev.readTerminal()
        if chunk:
            raw.extend(chunk)
        if len(raw) > TERMINAL_OUTPUT_LIMIT:
            raise RuntimeError("terminal output limit exceeded")
        parsed = parse_frame(bytes(raw), token)
        if parsed is not None:
            status, output = parsed
            return {
                "name": name,
                "command": text,
                "exit_code": status,
                "output": output,
                "raw": raw.decode("utf-8", errors="replace"),
            }
    tail = raw[-160:].decode("utf-8", errors="replace")
    raise TimeoutError("no complete terminal frame for %s (tail=%r)" % (name, tail))


def detect_camera_hash_algo(dev) -> str | None:
    """Detect whether the camera BusyBox provides ``sha256sum`` or ``md5sum``."""
    cached = getattr(dev, "_a7r3_hash_algo", None)
    if cached is not None:
        return cached or None
    res = command(dev, "busybox_applets", "busybox", 20)
    applets = set(re.findall(r"[a-zA-Z0-9_.\[\]-]+", res.get("output", "")))
    if "sha256sum" in applets:
        algo = "sha256"
    elif "md5sum" in applets:
        algo = "md5"
    else:
        algo = ""
    try:
        setattr(dev, "_a7r3_hash_algo", algo)
    except Exception:
        pass
    return algo or None


def shquote(text: str) -> str:
    """Single-quote a string for the camera's busybox ash."""
    return "'" + text.replace("'", "'\\''") + "'"


def default_out(prefix: str) -> Path:
    """Default output directory under ``linux/backups/``."""
    return ROOT / "backups" / (prefix + time.strftime("%Y%m%d-%H%M%S"))


def host_is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def restore_owner(*paths) -> None:
    if not host_is_root():
        return
    stat = ROOT.stat()
    for path in paths:
        try:
            os.chown(path, stat.st_uid, stat.st_gid)
        except OSError:
            pass


def restore_tree_owner(root: Path) -> None:
    if not host_is_root():
        return
    stat = ROOT.stat()
    for path in [root, *root.rglob("*")]:
        try:
            os.chown(path, stat.st_uid, stat.st_gid)
        except OSError:
            pass
