#!/usr/bin/env python3
"""Owner-authorized single-connection A7R3 service-terminal server.

One authenticated Senser session keeps the camera terminal open and accepts
structured actions or allow-listed read-only shell commands via a private local
request queue.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import a7r3_common as common

IDLE_TIMEOUT = 600
STOP_REQUESTED = threading.Event()
DENY = (
    (r"\bmkfs\b|\bmke2fs\b|\bmkdosfs\b|\bfdisk\b|\bflashcp\b|\bflash_erase\b", "filesystem/partition tooling"),
    (r"/dev/nflasha|/dev/mmcblk|/dev/mtd|\bdd\b.*\bof=/dev/", "block-device access"),
    (r"\brm\b[^|;&]*\s(-[a-z]*r[a-z]*|--recursive)\b", "recursive removal"),
    (r"\bmount\b|\bumount\b|\bremount\b", "mount operation"),
    (r"\binsmod\b|\brmmod\b|\bmodprobe\b", "kernel module operation"),
    (r"\breboot\b|\bhalt\b|\bpoweroff\b", "system power command"),
    (r"\bdate\b.*\s(-s\b|--set)", "setting the clock"),
    (r"\bdmesg\b.*\s-c\b", "clearing the kernel log"),
    (r"\bkill(?:all)?\b.*\b(im\.elf|158)\b", "killing im.elf drops service USB"),
)
READ_ONLY = re.compile(
    r"^\s*(busybox\s+)?(cat|ls|find|ps|du|df|grep|head|tail|wc|sha256sum|"
    r"md5sum|stat|readlink|pwd|uptime|date|uname|free|echo|id|dmesg)\b"
)
METACHARS = re.compile(r"[;|&<>`]|\$\(")
FIND_WRITE = re.compile(
    r"\bfind\b.*\s(-exec|-execdir|-delete|-ok|-okdir|-fprint|-fprintf|-fls)\b"
)

REQUEST_HANDLER = None
CLIENT_UID = None
CLIENT_GID = None


def refuse_reason(command: str, write_mode: bool = False, allow_module_ops: bool = False):
    if "\n" in command or "\r" in command:
        return "single-line commands only"
    if not command.isascii():
        return "ASCII only"
    if len(command) > 200:
        return "command too long (max 200)"
    low = command.lower()
    for pattern, why in DENY:
        if why == "kernel module operation" and allow_module_ops:
            continue
        if re.search(pattern, low):
            return "refused: " + why
    if not write_mode:
        unquoted = re.sub(r"'[^']*'", "", command)
        if METACHARS.search(unquoted):
            return "refused: shell metacharacters are disabled in read-only mode"
        if "/dev/" in unquoted:
            return "refused: /dev access is disabled in read-only mode"
        if FIND_WRITE.search(low):
            return "refused: find action flags are disabled in read-only mode"
        if not READ_ONLY.match(command) and not re.fullmatch(r"\s*busybox(?:\s+--list)?\s*", command):
            return "refused: not in the read-only allow-list (use --owner-authorized-write)"
    return None


def self_test() -> None:
    checks = 0
    for cmd in (
        "busybox --list",
        "busybox cat /proc/partitions",
        "ls -la /",
        "busybox grep -E '^(Name|Pid):' /proc/$$/status",
        "cat /version.txt",
        "busybox df -k /tmp_bt",
    ):
        assert refuse_reason(cmd) is None, cmd
        checks += 1
    for cmd in (
        "touch /tmp/x",
        "rm /tmp/x",
        "cat /dev/nflasha",
        "ls; rm -rf /",
        "find / -exec rm {} +",
        "echo $(reboot)",
        "busybox mount -o remount,rw /",
        "reboot",
        "kill -9 158",
    ):
        assert refuse_reason(cmd) is not None, cmd
        checks += 1
    for cmd in ("touch /tmp/x", "busybox rm /tmp/foo", "busybox cat /proc/uptime"):
        assert refuse_reason(cmd, write_mode=True) is None, cmd
        checks += 1
    for cmd in ("rm -rf /", "cat /dev/mmcblk0", "mount -o remount,rw /", "reboot", "killall im.elf"):
        assert refuse_reason(cmd, write_mode=True) is not None, cmd
        checks += 1
    assert refuse_reason("busybox insmod /tmp_bt/x.ko", write_mode=True, allow_module_ops=True) is None
    checks += 1
    print("SELFTEST_PASS:", checks, "checks")


def publish(path: Path, obj: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(temp, 0o600)
    if common.host_is_root() and CLIENT_UID is not None:
        os.chown(temp, CLIENT_UID, CLIENT_GID)
    temp.replace(path)


def prepare_session(path: Path) -> Path:
    if path.is_symlink():
        raise SystemExit("session directory must not be a symlink")
    path = path.resolve()
    if path.exists() and any(path.iterdir()):
        raise SystemExit("session directory must be new or empty; review the previous session first")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        identity = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"], text=True, errors="replace")
        match = re.search(r"S-1-\d+(?:-\d+)+", identity)
        if not match:
            raise RuntimeError("Cannot identify Windows user SID; session not started")
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", "*" + match.group() + ":(OI)(CI)F"],
            check=True,
            capture_output=True,
            text=True,
        )
    os.chmod(path, 0o700)
    if common.host_is_root() and CLIENT_UID is not None:
        os.chown(path, CLIENT_UID, CLIENT_GID)
    for child in (path / "requests", path / "responses"):
        child.mkdir(exist_ok=True, mode=0o700)
        os.chmod(child, 0o700)
        if common.host_is_root() and CLIENT_UID is not None:
            os.chown(child, CLIENT_UID, CLIENT_GID)
    return path


def run_preflight(camera, request: dict, session: Path) -> dict:
    expected = request.get("expect_version")
    expected_bytes = expected.encode("ascii") if expected else common.EXPECTED_VERSION
    versions = [common.check_version(camera, expected_bytes) for _ in range(2)]
    algo = common.detect_camera_hash_algo(camera.dev)

    cmds = (
        ("busybox_applets", "busybox"),
        ("uname", "busybox uname -a"),
        ("proc_version", "busybox cat /proc/version"),
        ("mounts", "busybox cat /proc/mounts"),
        ("meminfo", "busybox cat /proc/meminfo"),
        ("self_status", "busybox cat /proc/self/status"),
        ("partitions", "busybox cat /proc/partitions"),
        ("dev_nodes", "busybox ls -l /dev/nflasha* /dev/mmc* 2>/dev/null || true"),
    )
    collected: dict = {
        "action": "preflight",
        "version_raw_hex": [v.hex() for v in versions],
        "version_text": versions[0].decode("ascii", "replace").strip(),
        "camera_hash_algo": algo,
    }
    for key, cmd in cmds:
        res = common.command(camera.dev, "pre_" + key, cmd, 30)
        collected[key] = {"exit_code": res["exit_code"], "output": res["output"]}

    out_path = session / "preflight.json"
    publish(out_path, collected)
    collected["saved_file"] = out_path.name
    return collected


def _dispatch_action(camera, action: str, request: dict, session: Path, write_mode: bool, authorized_exec: bool, cancelled):
    if REQUEST_HANDLER is not None:
        return REQUEST_HANDLER(camera, request, session, write_mode)
    if action == "preflight":
        return run_preflight(camera, request, session)
    if action == "emmc-info":
        from a7r3_emmc_layout import dispatch

        return dispatch(camera, request, session, write_mode)
    if action == "sdm2-probe":
        from a7r3_emmc_layout import probe_sdm2

        return probe_sdm2(camera, request, session, write_mode)
    if action in ("backup-read", "backup-write"):
        from a7r3_backup_properties import dispatch

        return dispatch(camera, request, session, write_mode)
    if action == "bootrom-dump":
        from a7r3_bootrom_dump import dispatch

        return dispatch(camera, request, session, write_mode, authorized_exec=authorized_exec)
    if action == "raw-backup":
        from a7r3_backup_raw import dispatch

        return dispatch(camera, request, session, write_mode, cancelled=cancelled)
    raise ValueError(f"Unsupported action: {action!r}")


SUPPORTED_STRUCTURED = (
    "preflight",
    "emmc-info",
    "sdm2-probe",
    "backup-read",
    "backup-write",
    "bootrom-dump",
    "raw-backup",
)


def serve(
    session: Path,
    write_mode: bool,
    allow_module_ops: bool,
    driver: str,
    authorized_exec: bool = False,
    auto_driver: bool = False,
    force_model: bool = False,
    connector=None,
) -> None:
    inbox = session / "requests"
    responses = session / "responses"
    scope = "one authenticated A7R3 service session; local queue; read-only allow-list"
    if write_mode:
        scope += "; OWNER-AUTHORIZED: write mode enabled"
    if authorized_exec:
        scope += "; OWNER-AUTHORIZED: tmpfs BootROM helper exec enabled"

    state: dict = {
        "state": "connecting",
        "write_mode": write_mode,
        "exec_authorized": authorized_exec,
        "module_ops_authorized": allow_module_ops,
        "idle_timeout_seconds": IDLE_TIMEOUT,
        "scope": scope,
        "commands_completed": 0,
        "refused_count": 0,
        "stop_senser_skipped": True,
        "requires_power_cycle": True,
    }
    publish(session / "state.json", state)

    def cancelled() -> bool:
        marker = session / "cancel-backup"
        return STOP_REQUESTED.is_set() or (
            marker.is_file()
            and not marker.is_symlink()
            and (CLIENT_UID is None or marker.stat().st_uid == CLIENT_UID)
        )

    def callback(camera):
        camera.readHasp()
        attempted = False
        try:
            attempted = True
            camera.setTerminalEnable(True)
            common.drain(camera.dev, 0.8)
            state["state"] = "ready"
            state["session_started"] = time.time()
            publish(session / "state.json", state)

            last = time.monotonic()
            closing = False
            while not closing:
                if STOP_REQUESTED.is_set():
                    state["close_reason"] = "signal requested"
                    break
                requests = sorted(inbox.glob("*.json"))
                if not requests:
                    if time.monotonic() - last > IDLE_TIMEOUT:
                        state["close_reason"] = "idle timeout"
                        break
                    time.sleep(0.15)
                    continue
                for request_path in requests:
                    if request_path.name.startswith("."):
                        continue
                    if (
                        request_path.is_symlink()
                        or not request_path.is_file()
                        or not re.fullmatch(r"[0-9a-f]{32}\.json", request_path.name)
                        or request_path.stat().st_size >= 4096
                        or (CLIENT_UID is not None and request_path.stat().st_uid != CLIENT_UID)
                    ):
                        try:
                            request_path.unlink()
                        except OSError:
                            pass
                        continue
                    request = json.loads(request_path.read_text(encoding="utf-8"))
                    request_path.unlink()
                    action = request.get("action")
                    last = time.monotonic()
                    if action == "close":
                        publish(responses / request_path.name, {"action": action, "accepted": True})
                        closing = True
                        break
                    if action != "shell":
                        if REQUEST_HANDLER is None and action not in SUPPORTED_STRUCTURED:
                            publish(
                                responses / request_path.name,
                                {"error": f"unsupported action {action!r}"},
                            )
                            continue
                        try:
                            state["state"] = "executing"
                            state["action"] = action
                            publish(session / "state.json", state)
                            result = _dispatch_action(
                                camera, action, request, session, write_mode, authorized_exec, cancelled
                            )
                            state["commands_completed"] += 1
                            publish(responses / request_path.name, result)
                            state["state"] = "ready"
                            state.pop("action", None)
                            last = time.monotonic()
                            publish(session / "state.json", state)
                        except Exception as exc:
                            publish(responses / request_path.name, {"action": action, "error": str(exc)})
                            raise
                        continue

                    cmd_text = request.get("command", "")
                    if not isinstance(cmd_text, str):
                        publish(responses / request_path.name, {"error": "bad command field"})
                        continue
                    reason = refuse_reason(cmd_text, write_mode, allow_module_ops)
                    if reason:
                        state["refused_count"] += 1
                        publish(
                            responses / request_path.name,
                            {"action": "shell", "command": cmd_text, "refused": reason},
                        )
                        publish(session / "state.json", state)
                        continue
                    try:
                        state["state"] = "executing"
                        state["action"] = "shell"
                        publish(session / "state.json", state)
                        result = common.command(camera.dev, "shell", cmd_text, 60 if write_mode else 20)
                        state["commands_completed"] += 1
                        result.pop("raw", None)
                        result["sequence"] = state["commands_completed"]
                        publish(responses / request_path.name, result)
                        state["state"] = "ready"
                        state.pop("action", None)
                        last = time.monotonic()
                        publish(session / "state.json", state)
                    except Exception as exc:
                        publish(
                            responses / request_path.name,
                            {"action": "shell", "command": cmd_text, "error": repr(exc)},
                        )
                        raise
        finally:
            if attempted:
                try:
                    camera.setTerminalEnable(False)
                    state["terminal_closed"] = True
                except Exception as exc:  # noqa: BLE001
                    state["terminal_closed"] = False
                    state["terminal_close_error"] = repr(exc)

    try:
        if connector is not None:
            connector(callback)
        else:
            common.connect(
                callback,
                driver=driver,
                auto_driver=auto_driver,
                skip_stop_senser=True,
                force_model=force_model,
            )
        if state.get("state") == "connecting":
            raise RuntimeError("no authenticated camera callback")
        state["state"] = "closed"
        state["service_returned"] = True
    except Exception as exc:
        state["state"] = "failed"
        state["error"] = repr(exc)
        raise
    finally:
        publish(session / "state.json", state)
        common.restore_tree_owner(session)


def main() -> int:
    global CLIENT_UID, CLIENT_GID, IDLE_TIMEOUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", default="serve", choices=("serve",))
    parser.add_argument(
        "--session-dir",
        type=Path,
        default=common.ROOT / "session" / time.strftime("%Y%m%d-%H%M%S"),
    )
    parser.add_argument("--client-uid", type=int)
    parser.add_argument("--owner-authorized-write", action="store_true")
    parser.add_argument("--owner-authorized-exec", action="store_true")
    parser.add_argument("--allow-module-swap", action="store_true")
    parser.add_argument("--driver", default="libusb")
    parser.add_argument("--auto-driver", action="store_true")
    parser.add_argument("--force-model", action="store_true")
    parser.add_argument("--idle-timeout", type=int, default=IDLE_TIMEOUT)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0
    if args.idle_timeout <= 0:
        raise SystemExit("--idle-timeout must be positive")
    IDLE_TIMEOUT = args.idle_timeout
    if args.allow_module_swap and not args.owner_authorized_write:
        raise SystemExit("--allow-module-swap requires --owner-authorized-write")

    STOP_REQUESTED.clear()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: STOP_REQUESTED.set())

    if os.name == "nt":
        if args.client_uid is not None:
            raise SystemExit("--client-uid is POSIX-only")
        CLIENT_UID = CLIENT_GID = None
    else:
        CLIENT_UID = args.client_uid if args.client_uid is not None else os.getuid()
        if CLIENT_UID == 0:
            CLIENT_UID = int(os.environ.get("SUDO_UID", "0"))
        CLIENT_GID = os.getgid()

    session = prepare_session(args.session_dir)
    pointer = common.ROOT / "session" / "latest.txt"
    pointer.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    pointer.write_text(str(session) + "\n", encoding="utf-8")

    try:
        with (session / "server.log").open("w", encoding="utf-8") as log:
            with contextlib.redirect_stdout(_Tee(sys.stdout, log)), contextlib.redirect_stderr(_Tee(sys.stderr, log)):
                print("SESSION_DIR: " + str(session), flush=True)
                print("MODE: " + ("read-write" if args.owner_authorized_write else "read-only"), flush=True)
                serve(
                    session,
                    args.owner_authorized_write,
                    args.allow_module_swap,
                    args.driver,
                    authorized_exec=args.owner_authorized_exec,
                    auto_driver=args.auto_driver,
                    force_model=args.force_model,
                )
    finally:
        if common.host_is_root() and CLIENT_UID is not None:
            common.restore_owner(pointer)
    return 0


class _Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)
            stream.flush()

    def flush(self):
        for stream in self.streams:
            stream.flush()


if __name__ == "__main__":
    raise SystemExit(main())
