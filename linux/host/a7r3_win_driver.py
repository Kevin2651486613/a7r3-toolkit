#!/usr/bin/env python3
"""Windows temporary libusb-win32 driver manager for Sony A7R3 (MIT).

Temporarily binds `libusb-win32` (`libusb0`) to Sony Mass Storage (`054C:0BFF`)
and Service Mode (`054C:0336` / `054C:02A9`) using bundled `wdi-simple.exe`
(pbatard/libwdi, LGPL-3.0), and restores native Windows `USBSTOR` via `pnputil`
only when explicitly requested (`restore` subcommand or `auto_restore=True`).
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HOST_DIR = Path(__file__).resolve().parent
LINUX_DIR = HOST_DIR.parent
WDI_SIMPLE_EXE = LINUX_DIR / "win_driver" / "wdi-simple.exe"
BACKUP_FILE = LINUX_DIR / "session" / "driver_backup.json"
WINDOWS_INF_DIR = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "INF"

SONY_VID = 0x054C
MSC_PID = 0x0BFF
SENSER_PIDS = (0x0336, 0x02A9)
LIBUSB_WIN32_CLASS_GUID = "{EB781AAF-9C70-4523-A5DF-642A87ECA567}"

_HIDDEN_SUBPROCESS_KW: dict = (
    {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if sys.platform == "win32"
    else {}
)

_WDI_ERROR_NAMES: dict[int, str] = {
    -1: "WDI_ERROR_IO (Input/Output error)",
    -2: "WDI_ERROR_INVALID_PARAM (Invalid parameter)",
    -3: "WDI_ERROR_ACCESS (Access denied)",
    -4: "WDI_ERROR_NO_DEVICE (No such device)",
    -5: "WDI_ERROR_NOT_FOUND (Not found)",
    -6: "WDI_ERROR_BUSY (Resource busy)",
    -7: "WDI_ERROR_TIMEOUT (Operation timed out)",
    -8: "WDI_ERROR_OVERFLOW (Overflow)",
    -9: "WDI_ERROR_PENDING_INSTALLATION (Another installation pending)",
    -10: "WDI_ERROR_INTERRUPTED (Interrupted)",
    -11: "WDI_ERROR_RESOURCE (Could not allocate resource)",
    -12: "WDI_ERROR_NOT_SUPPORTED (Not supported)",
    -13: "WDI_ERROR_EXISTS (Already exists)",
    -14: "WDI_ERROR_USER_CANCEL (Cancelled by user)",
    -15: "WDI_ERROR_NEEDS_ADMIN (Needs administrator privileges)",
    -16: "WDI_ERROR_WOW64 (WOW64 mismatch)",
    -17: "WDI_ERROR_INF_SYNTAX (Invalid INF syntax)",
    -18: "WDI_ERROR_CAT_MISSING (Missing CAT file)",
    -19: "WDI_ERROR_UNSIGNED (Driver unsigned / policy rejected)",
    -99: "WDI_ERROR_OTHER (Other error)",
}


def _format_wdi_exit(rc: int) -> str:
    signed = rc - 0x100000000 if rc >= 0x80000000 else rc
    name = _WDI_ERROR_NAMES.get(signed)
    return f"{signed} / {name}" if name else f"{signed} (raw={rc})"


def is_windows() -> bool:
    return sys.platform == "win32"


def is_admin() -> bool:
    if not is_windows():
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def require_admin(action_desc: str = "Windows USB driver operation") -> None:
    if not is_windows():
        return
    if not is_admin():
        raise PermissionError(f"{action_desc} requires Windows Administrator privileges.")


def _decode_inf_text(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if b"\x00" in raw[:256]:
        return raw.decode("utf-16-le", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def list_sony_pnp_devices() -> list[dict]:
    """Query Windows PnP Sony USB devices as normalized dicts (locale-independent)."""
    if not is_windows():
        return []
    ps_cmd = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Get-PnpDevice | Where-Object { $_.InstanceId -match '^USB\\\\VID_054C&PID_' } "
        "| Select-Object Status,Class,FriendlyName,InstanceId,Service "
        "| ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        **_HIDDEN_SUBPROCESS_KW,
    )
    out = res.stdout.strip()
    if not out:
        return []
    try:
        parsed = json.loads(out)
    except json.JSONDecodeError:
        return []
    items = [parsed] if isinstance(parsed, dict) else list(parsed)
    result: list[dict] = []
    for item in items:
        inst = str(item.get("InstanceId") or "")
        m = re.search(r"VID_([0-9A-Fa-f]{4})&PID_([0-9A-Fa-f]{4})", inst)
        if not m:
            continue
        status = str(item.get("Status") or "")
        service = str(item.get("Service") or "")
        cls = str(item.get("Class") or "")
        result.append(
            {
                "vid": int(m.group(1), 16),
                "pid": int(m.group(2), 16),
                "instance_id": inst,
                "status": status,
                "present": status.upper() == "OK",
                "class_name": cls,
                "friendly_name": str(item.get("FriendlyName") or ""),
                "service": service,
                "service_lower": service.lower(),
            }
        )
    return result


def find_sony_libusb_infs(pids: set[int] | None = None) -> list[dict]:
    """Scan C:\\Windows\\INF\\oem*.inf directly for Sony libusb-win32 INFs."""
    if not is_windows() or not WINDOWS_INF_DIR.is_dir():
        return []
    found: list[dict] = []
    for inf_path in sorted(WINDOWS_INF_DIR.glob("oem*.inf")):
        try:
            text = _decode_inf_text(inf_path.read_bytes())
        except OSError:
            continue
        low = text.lower()
        if "vid_054c&pid_" not in low:
            continue
        is_libusb = (
            LIBUSB_WIN32_CLASS_GUID.lower() in low
            or "libusb-win32" in low
            or "libusb0.sys" in low
            or "libwdi" in low
        )
        if not is_libusb:
            continue
        inf_pids = {int(x, 16) for x in re.findall(r"vid_054c&pid_([0-9a-f]{4})", low)}
        if pids is not None and not (inf_pids & pids):
            continue
        name_m = re.search(r'(?im)^\s*DeviceName\s*=\s*"([^"]+)"', text)
        prov_m = re.search(r'(?im)^\s*Provider\s*=\s*"([^"]+)"', text)
        found.append(
            {
                "published_name": inf_path.name,
                "path": str(inf_path),
                "pids": sorted(inf_pids),
                "device_name": name_m.group(1) if name_m else "",
                "provider": prov_m.group(1) if prov_m else "",
            }
        )
    return found


def snapshot_driver_state() -> dict:
    return {
        "timestamp": int(time.time()),
        "devices": list_sony_pnp_devices(),
        "libusb_infs": find_sony_libusb_infs(),
    }


def save_backup(state: dict | None = None) -> Path:
    BACKUP_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = state if state is not None else snapshot_driver_state()
    BACKUP_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return BACKUP_FILE


def clear_backup() -> None:
    try:
        if BACKUP_FILE.is_file():
            BACKUP_FILE.unlink()
    except OSError:
        pass


def install_libusb0_for_pid(
    vid: int,
    pid: int,
    device_name: str,
    timeout: int = 120,
) -> None:
    """Install temporary libusb-win32 driver for a connected USB device via wdi-simple.exe."""
    require_admin("Install temporary libusb-win32 driver")
    if not WDI_SIMPLE_EXE.is_file():
        raise FileNotFoundError(f"Missing Windows driver tool: {WDI_SIMPLE_EXE}")

    inf_name = f"a7r3_temp_{vid:04x}_{pid:04x}.inf"
    print(f"[*] Installing temporary libusb-win32 driver for 0x{vid:04x}:0x{pid:04x}...", flush=True)
    with tempfile.TemporaryDirectory(prefix="a7r3_wdi_") as tmp_dir:
        tmp_root = Path(tmp_dir).resolve()
        staged_exe = tmp_root / "wdi-simple.exe"
        drv_dir = tmp_root / "drv"
        drv_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(WDI_SIMPLE_EXE, staged_exe)
        cmd = [
            str(staged_exe),
            "--vid", f"0x{vid:04x}",
            "--pid", f"0x{pid:04x}",
            "--type", "1",
            "--name", device_name,
            "--inf", inf_name,
            "--dest", str(drv_dir),
            "--timeout", "60000",
            "--log", "0",
        ]
        res = subprocess.run(
            cmd,
            cwd=str(tmp_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_HIDDEN_SUBPROCESS_KW,
        )

    deadline = time.time() + 15.0
    bound = False
    while time.time() < deadline:
        devs = list_sony_pnp_devices()
        if any(d["present"] and d["vid"] == vid and d["pid"] == pid and d["service_lower"] == "libusb0" for d in devs):
            bound = True
            break
        time.sleep(0.5)

    if res.returncode != 0 and not bound:
        detail = (res.stdout + "\n" + res.stderr).strip()
        raise RuntimeError(
            f"wdi-simple.exe failed for 0x{vid:04x}:0x{pid:04x} (exit={_format_wdi_exit(res.returncode)})"
            + (f":\n{detail}" if detail else "")
        )
    if not bound:
        raise RuntimeError(f"Driver install finished, but 0x{vid:04x}:0x{pid:04x} is not bound to libusb0.")
    print(f"[+] 0x{vid:04x}:0x{pid:04x} bound to libusb0.", flush=True)


def ensure_camera_driver_for_entry() -> dict:
    """Ensure the currently connected Sony A7R3 (MSC or Service Mode) uses libusb0."""
    require_admin("Check/install Sony USB driver")
    present = [d for d in list_sony_pnp_devices() if d["present"]]
    if not present:
        raise RuntimeError(
            "No online Sony USB device (0x054C) detected. Connect the camera in Mass Storage mode."
        )

    for d in present:
        if d["pid"] in SENSER_PIDS:
            if d["service_lower"] != "libusb0":
                install_libusb0_for_pid(SONY_VID, d["pid"], "Sony Service Mode (Temp libusb)")
            return {"mode": "senser", "pid": d["pid"]}

    msc_devs = [
        d for d in present
        if d["service_lower"] in ("usbstor", "libusb0")
        or d["class_name"].lower() in ("usb", "libusb-win32 devices")
    ]
    if msc_devs:
        d = msc_devs[0]
        if d["service_lower"] != "libusb0":
            install_libusb0_for_pid(SONY_VID, d["pid"], "Sony ILCE-7RM3 MSC (Temp libusb)")
        return {"mode": "msc", "pid": d["pid"]}

    if any("mtp" in d["service_lower"] or d["class_name"].upper() == "WPD" for d in present):
        raise RuntimeError(
            "Camera is currently in MTP mode; switch USB Connection to Mass Storage."
        )

    desc = ", ".join(f"0x{d['pid']:04X}({d['service'] or d['class_name']})" for d in present)
    raise RuntimeError(f"Unexpected Sony USB state: {desc}")


def ensure_service_mode_driver_ready(seen_pids: set[int] | None = None) -> bool:
    """Bind libusb0 if Service Mode PID 0336/02A9 appears unbound during transition."""
    if not is_windows():
        return False
    present = [d for d in list_sony_pnp_devices() if d["present"] and d["pid"] in SENSER_PIDS]
    for d in present:
        if d["service_lower"] == "libusb0":
            return True
        if seen_pids is not None and d["pid"] in seen_pids:
            continue
        if not is_admin():
            return False
        if seen_pids is not None:
            seen_pids.add(d["pid"])
        install_libusb0_for_pid(SONY_VID, d["pid"], "Sony Service Mode (Temp libusb)")
        return True
    return False


def restore_all_sony_drivers(verbose: bool = True) -> dict:
    """Remove Sony (VID 054C) libusb-win32 INF packages and re-scan PnP to restore USBSTOR."""
    if not is_windows():
        return {"removed": [], "remaining": [], "errors": []}
    require_admin("Restore native Sony USB drivers")

    infs = find_sony_libusb_infs()
    removed: list[dict] = []
    errors: list[str] = []

    for info in infs:
        pub = info["published_name"]
        pids_str = ",".join(f"0x{p:04X}" for p in info["pids"])
        res = subprocess.run(
            ["pnputil", "/delete-driver", pub, "/uninstall", "/force"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            **_HIDDEN_SUBPROCESS_KW,
        )
        if res.returncode in (0, 3010):
            removed.append(info)
            if verbose:
                print(f"[+] Uninstalled {pub} (PID={pids_str})", flush=True)
        else:
            msg = f"{pub} (PID={pids_str}) uninstall failed exit={res.returncode}: {(res.stdout + res.stderr).strip()}"
            errors.append(msg)
            if verbose:
                print(f"[!] {msg}", file=sys.stderr, flush=True)

    subprocess.run(
        ["pnputil", "/scan-devices"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        **_HIDDEN_SUBPROCESS_KW,
    )
    time.sleep(1.0)

    remaining = find_sony_libusb_infs()
    if not remaining and not errors:
        clear_backup()
    return {"removed": removed, "remaining": remaining, "errors": errors}


class SonyDriverGuard:
    """Context manager that binds libusb-win32 and optionally restores on exit."""

    def __init__(self, auto_restore: bool = False):
        self.auto_restore = auto_restore
        self.active = False

    def __enter__(self):
        if not is_windows():
            return self
        require_admin("Manage Sony USB drivers")
        save_backup(snapshot_driver_state())
        self.active = True
        try:
            ensure_camera_driver_for_entry()
        except Exception:
            if not find_sony_libusb_infs():
                clear_backup()
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self.active or not self.auto_restore or not is_windows():
            return False
        try:
            restore_all_sony_drivers(verbose=True)
        except Exception as restore_exc:
            print(f"[!] Driver restore error: {restore_exc}", file=sys.stderr, flush=True)
        return False


def format_status_lines() -> list[str]:
    if not is_windows():
        return ["Non-Windows host; libusb-win32 driver helper is Windows-only."]
    lines: list[str] = []
    present = [d for d in list_sony_pnp_devices() if d["present"]]
    infs = find_sony_libusb_infs()
    if present:
        for d in present:
            lines.append(
                f"Connected: 0x054C:0x{d['pid']:04X} | Class={d['class_name']} | Service={d['service'] or '(none)'} | {d['friendly_name']}"
            )
    else:
        lines.append("Connected: no online Sony (0x054C) USB device")
    if infs:
        for inf in infs:
            pids_str = ",".join(f"0x{p:04X}" for p in inf["pids"])
            lines.append(f"Installed libusb-win32 INF: {inf['published_name']} (PID={pids_str}, {inf['device_name'] or inf['provider']})")
    else:
        lines.append("Installed libusb-win32 INF: none")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="Sony A7R3 Windows USB driver manager")
    ap.add_argument("action", choices=("status", "install-msc", "install-senser", "restore"))
    args = ap.parse_args()

    if args.action == "status":
        for line in format_status_lines():
            print(line)
        return 0
    if args.action == "install-msc":
        info = ensure_camera_driver_for_entry()
        print(f"OK: {info}")
        return 0
    if args.action == "install-senser":
        present = [d for d in list_sony_pnp_devices() if d["present"] and d["pid"] in SENSER_PIDS]
        pid = present[0]["pid"] if present else SENSER_PIDS[0]
        install_libusb0_for_pid(SONY_VID, pid, "Sony Service Mode (Temp libusb)")
        return 0
    if args.action == "restore":
        res = restore_all_sony_drivers(verbose=True)
        return 0 if not res["errors"] and not res["remaining"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
