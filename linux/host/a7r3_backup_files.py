#!/usr/bin/env python3
"""Read-only, file-level backup of the A7R3 over the service terminal."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import posixpath
import re
import time
from pathlib import Path

import a7r3_common as common

MODES = {
    "inventory": (),
    "critical": ("/setting", "/cert", "/lens", "/etc"),
    "system": ("/setting", "/cert", "/lens", "/etc", "/system", "/bin", "/sbin", "/lib"),
    "usr": ("/setting", "/cert", "/lens", "/etc", "/system", "/bin", "/sbin", "/lib", "/usr"),
}
INVENTORY_ROOTS = ("/setting", "/cert", "/lens", "/etc", "/system", "/bin", "/sbin", "/lib", "/usr", "/tmp", "/log")
CHUNK = 32768
COMMAND_TIMEOUT = 120


def run(dev, label: str, text: str, timeout: float = COMMAND_TIMEOUT) -> dict:
    result = common.command(dev, label, text, timeout)
    if result["exit_code"] != 0 and not result["output"].strip():
        raise RuntimeError(f"{label} failed with exit {result['exit_code']}")
    return result


def camera_size(dev, path: str) -> int:
    result = run(dev, "size", "busybox wc -c < " + common.shquote(path))
    match = re.search(r"(\d+)", result["output"])
    if not match:
        raise RuntimeError("cannot parse size for " + path)
    return int(match.group(1))


def camera_digest(dev, path: str, algo: str) -> str:
    applet = "sha256sum" if algo == "sha256" else "md5sum"
    regex = r"^([0-9a-fA-F]{64})" if algo == "sha256" else r"^([0-9a-fA-F]{32})"
    result = run(dev, algo, f"busybox {applet} {common.shquote(path)}")
    match = re.search(regex, result["output"])
    if not match:
        raise RuntimeError(f"cannot parse {algo} for {path}")
    return match.group(1).lower()


def safe_destination(root: Path, camera_path: str) -> Path:
    parts = [part for part in camera_path.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise RuntimeError("refusing unsafe camera path: " + camera_path)
    return root.joinpath(*parts)


def transfer(camera, camera_path: str, size: int, destination: Path, algo: str) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256() if algo == "sha256" else hashlib.md5()
    try:
        resp, data = common.read_path(camera, camera_path)
        if resp in (0, 1) and len(data) == size:
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            digest.update(data)
            return digest.hexdigest()
    except Exception:
        pass

    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        offset = 0
        while offset < size:
            length = min(CHUNK, size - offset)
            cmd = (
                "busybox dd if=%s bs=%d skip=%d count=1 2>/dev/null | busybox base64"
                % (common.shquote(camera_path), CHUNK, offset // CHUNK)
            )
            result = run(camera.dev, "read", cmd)
            data = base64.b64decode(result["output"], validate=False)
            if len(data) != length:
                raise RuntimeError(f"short read for {camera_path} at {offset}: {len(data)} != {length}")
            handle.write(data)
            digest.update(data)
            offset += length
        handle.flush()
        os.fsync(handle.fileno())
    return digest.hexdigest()


DIRECTORY_LOOP = (
    '[ ! -L "$d" ]&&[ -d "$d" ]&&[ -r "$d" ]&&[ -x "$d" ]&&{ '
    'for p in "$d"/* "$d"/.[!.]* "$d"/..?*;do '
    '[ -L "$p" ]||{ [ -f "$p" ]&&printf \'F%s\\0\' "$p";'
    '[ -d "$p" ]&&printf \'D%s\\0\' "$p";};done;true;}'
)


def mount_devices(dev) -> dict[str, str]:
    result = common.command(dev, "inventory_mounts", "busybox cat /proc/self/mountinfo", COMMAND_TIMEOUT)
    if result["exit_code"] != 0:
        raise RuntimeError("cannot read mountinfo: " + result["output"].strip())
    mounts = {}
    for line in result["output"].splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) < 10 or "-" not in fields or not re.fullmatch(r"\d+:\d+", fields[2]):
            raise RuntimeError("invalid mountinfo record")
        mountpoint = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
        mounts[mountpoint] = fields[2]
    if "/" not in mounts:
        raise RuntimeError("mountinfo has no root filesystem")
    return mounts


def device_for(path: str, mounts: dict[str, str]) -> str:
    matches = [
        mount for mount in mounts
        if mount == "/" or path == mount or path.startswith(mount.rstrip("/") + "/")
    ]
    return mounts[max(matches, key=len)]


def directory_entries(dev, directory: str) -> list[tuple[str, str]]:
    assigned = common.command(dev, "inventory_path", "d=" + common.shquote(directory), COMMAND_TIMEOUT)
    if assigned["exit_code"] != 0:
        raise RuntimeError("cannot select directory: " + assigned["output"].strip())
    result = common.command(dev, "inventory", DIRECTORY_LOOP, COMMAND_TIMEOUT)
    if result["exit_code"] != 0:
        raise RuntimeError(f"directory error: {directory}: {result['output'].strip()}")
    body = result["output"].rstrip("\r\n")
    if not body:
        return []
    if not body.endswith("\0"):
        raise RuntimeError("incomplete directory listing: " + directory)
    entries = []
    for record in body[:-1].split("\0"):
        kind, path = record[:1], record[1:]
        if directory == "/" and path.startswith("//"):
            path = path[1:]
        if (
            kind not in ("F", "D")
            or not path.isascii()
            or "\r" in path
            or "\n" in path
            or posixpath.dirname(path) != directory
            or posixpath.basename(path) in ("", ".", "..")
        ):
            raise RuntimeError("invalid directory entry under " + directory)
        entries.append((kind, path))
    return entries


def inventory(dev, roots) -> tuple[list[str], list[dict]]:
    files: list[str] = []
    errors: list[dict] = []
    seen = set()
    try:
        mounts = mount_devices(dev)
    except Exception as exc:
        return files, [{"root": "/proc/self/mountinfo", "error": str(exc)}]
    for root in roots:
        if root == "/version.txt":
            if root not in seen:
                seen.add(root)
                files.append(root)
            continue
        root = posixpath.normpath(root)
        root_device = device_for(root, mounts)
        pending = [root]
        visited = set()
        while pending:
            directory = pending.pop()
            if directory in visited:
                continue
            visited.add(directory)
            try:
                entries = directory_entries(dev, directory)
            except Exception as exc:
                errors.append({"root": root, "path": directory, "error": str(exc)})
                continue
            for kind, path in entries:
                if device_for(path, mounts) != root_device:
                    continue
                if kind == "D":
                    pending.append(path)
                elif path not in seen:
                    seen.add(path)
                    files.append(path)
    return files, errors


def backup(camera, out: Path, phase: str, *, max_file_bytes: int, max_files: int) -> dict:
    algo = common.detect_camera_hash_algo(camera.dev) or "sha256"
    result: dict = {
        "tool": "a7r3_backup_files.py",
        "phase": phase,
        "hash_algo": algo,
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "files": [],
        "inventory_errors": [],
        "completed": False,
    }
    if phase == "inventory":
        files, errors = inventory(camera.dev, INVENTORY_ROOTS)
        result["inventory"] = files
        result["inventory_errors"] = errors
        result["completed"] = not errors
        return result

    roots = list(MODES[phase]) + ["/version.txt"]
    files, errors = inventory(camera.dev, roots)
    result["inventory_errors"] = errors
    if max_files:
        files = files[:max_files]
    result["inventory_count"] = len(files)

    for index, camera_path in enumerate(files, 1):
        print(f"FILE {index}/{len(files)} {camera_path}", flush=True)
        record: dict = {"path": camera_path}
        result["files"].append(record)
        try:
            size = camera_size(camera.dev, camera_path)
            record["size"] = size
            if max_file_bytes and size > max_file_bytes:
                record["skipped"] = "larger than --max-file-bytes"
                continue
            cam_hash = camera_digest(camera.dev, camera_path, algo)
            record["camera_hash"] = cam_hash
            destination = safe_destination(out / "files", camera_path)
            host_hash = transfer(camera, camera_path, size, destination, algo)
            record["file"] = str(destination.relative_to(out))
            record["host_hash"] = host_hash
            record["host_size"] = destination.stat().st_size
            record["match"] = host_hash == cam_hash and record["host_size"] == size
            if not record["match"]:
                raise RuntimeError("hash mismatch for " + camera_path)
        except Exception as exc:  # noqa: BLE001
            record["error"] = repr(exc)
    result["completed"] = not errors and all("error" not in item for item in result["files"])
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=tuple(MODES), default="critical")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--max-file-bytes", type=int, default=4 * 1024 * 1024)
    parser.add_argument("--max-files", type=int, default=0)
    parser.add_argument("--driver", default="libusb")
    parser.add_argument("--auto-driver", action="store_true")
    parser.add_argument("--force-model", action="store_true")
    args = parser.parse_args()

    out = args.out.resolve() if args.out else common.default_out("a7r3-file-")
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    result = None

    def callback(camera):
        nonlocal result
        camera.readHasp()
        common.check_version(camera)
        camera.setTerminalEnable(True)
        try:
            common.drain(camera.dev, 0.5)
            result = backup(
                camera, out, args.phase, max_file_bytes=args.max_file_bytes, max_files=args.max_files
            )
        finally:
            camera.setTerminalEnable(False)

    try:
        common.connect(callback, driver=args.driver, auto_driver=args.auto_driver, force_model=args.force_model)
    finally:
        if result is not None:
            (out / "manifest.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        common.restore_tree_owner(out)
    return 0 if result and result.get("completed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
