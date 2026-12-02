#!/usr/bin/env python3
"""Two-pass raw eMMC backup for Sony A7R3 over an authenticated Senser session.

Supports two transfer modes on the single active USB session:
  * ``tmpfs`` (default): stages bounded chunks (default 8 MiB) inside a
    verified ``/tmp_bt`` tmpfs directory (or dedicated 16 MiB tmpfs mount if
    needed), verifies camera-side hash and byte length per chunk, pulls via
    FileControl READ (0xff01), and cleans up every chunk immediately.
  * ``filecontrol``: streams ``/dev/nflasha*`` directly via FileControl READ
    with zero camera-side writes (if supported by the camera firmware).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import a7r3_common as common
import a7r3_emmc_layout as emmc

SUPPORTED_CHUNK_KIB = (512, 1024, 2048, 4096, 8192)
SUPPORTED_MODES = ("tmpfs", "filecontrol")


class BackupCancelled(Exception):
    """Raised cleanly at a completed chunk boundary when cancellation is requested."""


def write_sums(folder: Path, reads: list[dict]) -> None:
    text = "".join("%s  %s\n" % (row["sha256"], row["file"]) for row in reads)
    (Path(folder) / "SHA256SUMS").write_text(text, encoding="utf-8", newline="\n")


def save_manifest(out: Path, result: dict) -> None:
    tmp = out / "manifest.json.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out / "manifest.json")


class Sink:
    """Streaming receiver: writes .part, computes whole-file and 1 MiB chunk SHA-256."""

    def __init__(self, file, expected: int):
        self.file = file
        self.expected = expected
        self.size = 0
        self.sha = hashlib.sha256()
        self.pending = bytearray()
        self.chunks: list[str] = []
        self.started = time.monotonic()
        self.last_report = self.started

    def write(self, data: bytes) -> None:
        if self.size + len(data) > self.expected:
            raise RuntimeError("response exceeds expected region capacity")
        self.file.write(data)
        self.sha.update(data)
        self.size += len(data)
        self.pending.extend(data)
        while len(self.pending) >= 1048576:
            self.chunks.append(hashlib.sha256(self.pending[:1048576]).hexdigest())
            del self.pending[:1048576]
        now = time.monotonic()
        if now - self.last_report >= 10.0:
            elapsed = max(now - self.started, 1e-6)
            print(
                "PROGRESS %s %d/%d bytes %.2f MiB/s"
                % (self.file.name, self.size, self.expected, self.size / 1048576 / elapsed),
                flush=True,
            )
            self.last_report = now


def _parse_mount_capacity(options: list[str]) -> int:
    value = next((item[5:] for item in options if item.startswith("size=")), "")
    match = re.fullmatch(r"(\d+)([kKmM]?)", value)
    if not match:
        return 0
    mult = {"": 1, "k": 1024, "m": 1048576}[match[2].lower()]
    return int(match[1]) * mult


def _parse_meminfo_avail_kib(mem_text: str) -> int:
    values = {
        k: int(v)
        for k, v in re.findall(r"^(MemFree|Cached|Buffers|Shmem):\s+(\d+) kB", mem_text, re.M)
    }
    if not {"MemFree", "Cached", "Buffers"} <= values.keys():
        raise ValueError("Missing memory capacity information in /proc/meminfo")
    return sum(values[k] for k in ("MemFree", "Cached", "Buffers")) - values.get("Shmem", 0)


def _df_avail_bytes(dev, path: str) -> int | None:
    res = common.command(dev, "tmpbt_df", f"busybox df -k {common.shquote(path)} 2>/dev/null || true", 20)
    for line in res["output"].splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 4 and cols[3].isdecimal():
            return int(cols[3]) * 1024
    return None


@contextmanager
def tmpfs_staging(camera, chunk_bytes: int):
    """Prepare a verified /tmp_bt tmpfs staging directory (or dedicated 16M mount)."""
    mounts = common.command(camera.dev, "mounts", "busybox cat /proc/mounts", 20)
    if mounts["exit_code"]:
        raise RuntimeError("Failed to read /proc/mounts")
    rows = [
        line.split()
        for line in mounts["output"].splitlines()
        if len(line.split()) >= 4 and line.split()[1] == "/tmp_bt"
    ]
    if len(rows) != 1 or rows[0][2] != "tmpfs":
        raise RuntimeError("/tmp_bt is not a tmpfs mount; refusing temporary staging")

    meminfo = common.command(camera.dev, "meminfo", "busybox cat /proc/meminfo", 20)
    if meminfo["exit_code"]:
        raise RuntimeError("Failed to read /proc/meminfo")
    avail_kib = _parse_meminfo_avail_kib(meminfo["output"])
    if avail_kib < 32768:
        raise ValueError("Need at least 32 MiB free/reclaimable RAM on camera")

    algo = common.detect_camera_hash_algo(camera.dev)
    if algo is None:
        raise RuntimeError("Camera BusyBox provides neither sha256sum nor md5sum")

    cap_bytes = _parse_mount_capacity(rows[0][3].split(","))
    df_free = _df_avail_bytes(camera.dev, "/tmp_bt")
    usable = min(x for x in (cap_bytes, df_free) if x) if (cap_bytes or df_free) else 0
    need_dedicated = usable < chunk_bytes + 2 * 1048576

    base_dir = f"/tmp_bt/a7r3-raw-{uuid.uuid4().hex[:8]}"
    mount_dir = f"{base_dir}/buf"
    created_base = False
    mounted_dedicated = False
    cleanup_info: dict = {
        "mode": "tmpfs",
        "camera_hash_algo": algo,
        "chunk_bytes": chunk_bytes,
        "free_reclaimable_kib": avail_kib,
        "dedicated_tmpfs": need_dedicated,
        "staging_removed": False,
    }

    try:
        mk = common.command(camera.dev, "mk_stage", f"busybox mkdir -m 700 {base_dir}", 20)
        if mk["exit_code"]:
            raise RuntimeError("Failed to create staging directory under /tmp_bt")
        created_base = True
        stage_dir = base_dir
        if need_dedicated:
            mk2 = common.command(camera.dev, "mk_buf", f"busybox mkdir -m 700 {mount_dir}", 20)
            if mk2["exit_code"]:
                raise RuntimeError("Failed to create dedicated tmpfs mountpoint")
            mnt = common.command(
                camera.dev,
                "mount_buf",
                f"busybox mount -t tmpfs -o size=16m,mode=700 a7rbuf {mount_dir}",
                20,
            )
            if mnt["exit_code"]:
                raise RuntimeError("Failed to mount dedicated 16 MiB tmpfs")
            mounted_dedicated = True
            verify_m = common.command(camera.dev, "verify_mount", "busybox cat /proc/mounts", 20)
            mrows = [
                line.split()
                for line in verify_m["output"].splitlines()
                if len(line.split()) >= 4 and line.split()[1] == mount_dir
            ]
            if len(mrows) != 1 or mrows[0][:3] != ["a7rbuf", mount_dir, "tmpfs"]:
                raise RuntimeError("Dedicated tmpfs mount identity check failed")
            stage_dir = mount_dir
        cleanup_info["stage_dir"] = stage_dir
        yield stage_dir, algo, cleanup_info
    finally:
        cleanup_errors: list[str] = []
        try:
            if created_base:
                common.command(
                    camera.dev,
                    "rm_chunk",
                    f"busybox rm -f {base_dir}/chunk.bin {mount_dir}/chunk.bin",
                    20,
                )
            if mounted_dedicated:
                um = common.command(
                    camera.dev,
                    "umount_buf",
                    f"cd / && busybox umount {mount_dir}",
                    20,
                )
                if um["exit_code"]:
                    cleanup_errors.append("umount failed: " + um["output"].strip())
                else:
                    check_m = common.command(camera.dev, "chk_umount", "busybox cat /proc/mounts", 20)
                    if any(
                        len(line.split()) >= 2 and line.split()[1] == mount_dir
                        for line in check_m["output"].splitlines()
                    ):
                        cleanup_errors.append("dedicated tmpfs remains mounted")
                    else:
                        common.command(camera.dev, "rmdir_buf", f"busybox rmdir {mount_dir}", 20)
            if created_base:
                common.command(camera.dev, "rmdir_stage", f"busybox rmdir {base_dir}", 20)
                chk = common.command(camera.dev, "chk_rm", f"busybox ls -ld {base_dir} 2>/dev/null", 20)
                cleanup_info["staging_removed"] = chk["exit_code"] != 0
                if not cleanup_info["staging_removed"]:
                    cleanup_errors.append("staging directory still exists")
        except Exception as exc:  # noqa: BLE001
            cleanup_errors.append(repr(exc))
        if cleanup_errors:
            cleanup_info["cleanup_errors"] = cleanup_errors


def _read_region_tmpfs(
    camera,
    device: str,
    size: int,
    sink: Sink,
    stage_dir: str,
    algo: str,
    chunk_bytes: int,
    cancelled,
) -> dict:
    path = "/dev/" + device
    chunk_file = f"{stage_dir}/chunk.bin"
    stats = {
        "mode": "tmpfs",
        "chunk_bytes": chunk_bytes,
        "camera_hash_algo": algo,
        "chunks": 0,
        "command_seconds": 0.0,
        "transfer_seconds": 0.0,
        "verify_seconds": 0.0,
    }
    hash_cmd = f"busybox sha256sum {chunk_file}" if algo == "sha256" else f"busybox md5sum {chunk_file}"
    hash_re = re.compile(r"([0-9a-fA-F]{64})" if algo == "sha256" else r"([0-9a-fA-F]{32})")

    try:
        for offset in range(0, size, chunk_bytes):
            if cancelled():
                raise BackupCancelled("Cancelled by owner at completed chunk boundary")
            count = min(chunk_bytes, size - offset)
            if offset % 65536 == 0 and count % 65536 == 0:
                bs = 65536
                skip = offset // 65536
                blocks = count // 65536
            else:
                bs = 4096
                skip = offset // 4096
                blocks = count // 4096

            t0 = time.monotonic()
            cmd = (
                f"busybox dd if={path} of={chunk_file} bs={bs} skip={skip} count={blocks} "
                f"2>/dev/null && {hash_cmd}"
            )
            res = common.command(camera.dev, "dd_chunk", cmd, 120)
            stats["command_seconds"] += time.monotonic() - t0
            if res["exit_code"]:
                raise RuntimeError(f"Camera dd/hash failed on {path}@{offset}: {res['output']}")
            match = hash_re.search(res["output"])
            if not match:
                raise RuntimeError(f"Missing {algo} digest in camera response: {res['output']!r}")
            expected_hash = match.group(1).lower()

            t1 = time.monotonic()
            resp, data = common.read_path(camera, chunk_file)
            stats["transfer_seconds"] += time.monotonic() - t1
            if resp not in (0, 1):
                raise RuntimeError(f"FileControl READ failed on {chunk_file}: resp={resp!r}")

            t2 = time.monotonic()
            if len(data) != count:
                raise RuntimeError(f"Chunk length mismatch at {path}@{offset}: {len(data)} != {count}")
            got_hash = (
                hashlib.sha256(data).hexdigest() if algo == "sha256" else hashlib.md5(data).hexdigest()
            )
            if got_hash != expected_hash:
                raise RuntimeError(
                    f"Camera/host {algo} mismatch at {path}@{offset}: {expected_hash} != {got_hash}"
                )
            sink.write(data)
            stats["verify_seconds"] += time.monotonic() - t2
            stats["chunks"] += 1

            rm = common.command(camera.dev, "rm_chunk", f"busybox rm -f {chunk_file}", 20)
            if rm["exit_code"]:
                raise RuntimeError(f"Failed to remove chunk {chunk_file}")
    finally:
        common.command(camera.dev, "rm_chunk_finally", f"busybox rm -f {chunk_file}", 20)
    return stats


def _receive_pass(
    camera,
    out: Path,
    result: dict,
    device: str,
    iteration: int,
    mode: str,
    stage_ctx,
    chunk_bytes: int,
    cancelled,
) -> dict:
    live = emmc.collect(camera)
    result.setdefault("geometry_checks", []).append(
        {"device": device, "iteration": iteration, **live}
    )
    save_manifest(out, result)
    if emmc.validate(live["partitions"], live["layout"]) != result["regions"]:
        raise RuntimeError("eMMC geometry changed during backup")

    size = result["regions"][device]
    path = "/dev/" + device
    dest = out / f"{device}.read{iteration}.bin"
    partial = dest.with_suffix(".bin.part")
    row = {
        "device": path,
        "iteration": iteration,
        "expected_bytes": size,
        "file": dest.name,
        "complete": False,
        "mode": mode,
    }
    result["reads"].append(row)
    save_manifest(out, result)

    started = time.monotonic()
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        sink = Sink(handle, size)
        try:
            if mode == "tmpfs":
                stage_dir, algo, _ = stage_ctx
                row["transfer_stats"] = _read_region_tmpfs(
                    camera, device, size, sink, stage_dir, algo, chunk_bytes, cancelled
                )
                row["response"] = 0
            else:
                if cancelled():
                    raise BackupCancelled("Cancelled by owner before region read")
                resp, _ = common.read_path(camera, path, sink)
                row["response"] = resp
                if resp not in (0, 1) or sink.size != size:
                    raise RuntimeError(f"FileControl read failed or length mismatch on {device}: {resp!r}")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            row.update(
                bytes=sink.size,
                sha256=sink.sha.hexdigest(),
                seconds=time.monotonic() - started,
            )
            if sink.pending:
                sink.chunks.append(hashlib.sha256(sink.pending).hexdigest())
            row["chunk_sha256_1MiB"] = sink.chunks
            save_manifest(out, result)

    digest = hashlib.sha256()
    with partial.open("rb") as reread:
        for blk in iter(lambda: reread.read(4 * 1048576), b""):
            digest.update(blk)
    row["host_reread_sha256"] = digest.hexdigest()
    if row["host_reread_sha256"] != row["sha256"]:
        raise RuntimeError("host saved file hash mismatch on " + partial.name)
    partial.rename(dest)
    row["complete"] = True
    save_manifest(out, result)
    print(
        "READ_COMPLETE "
        + json.dumps({k: v for k, v in row.items() if k != "chunk_sha256_1MiB"}),
        flush=True,
    )
    return row


def run_backup(
    camera,
    out: Path,
    *,
    passes: int = 2,
    mode: str = "tmpfs",
    chunk_kib: int = 8192,
    expected_version: bytes = common.EXPECTED_VERSION,
    requested_regions: list[str] | None = None,
    cancelled=lambda: False,
) -> dict:
    if passes not in (1, 2):
        raise ValueError("passes must be 1 or 2")
    if mode not in SUPPORTED_MODES:
        raise ValueError("mode must be one of: " + ", ".join(SUPPORTED_MODES))
    if chunk_kib not in SUPPORTED_CHUNK_KIB:
        raise ValueError("chunk_kib must be one of: " + ", ".join(map(str, SUPPORTED_CHUNK_KIB)))

    common.set_terminal_timeout(camera, 30000)
    for _ in range(2):
        common.check_version(camera, expected_version)

    initial = emmc.collect(camera)
    mounts_res = common.command(camera.dev, "mounts_init", "busybox cat /proc/mounts", 20)
    regions = emmc.validate(initial["partitions"], initial["layout"])

    if requested_regions is not None:
        unknown = [r for r in requested_regions if r not in regions]
        if unknown:
            raise ValueError("Unknown or unexposed eMMC region(s): " + ", ".join(unknown))
        target_regions = list(requested_regions)
    else:
        target_regions = list(regions.keys())

    total_need = passes * sum(regions[r] for r in target_regions) + 1024 ** 3
    if shutil.disk_usage(out).free < total_need:
        raise RuntimeError(f"Insufficient free host disk space: need >= {total_need} bytes")

    started = time.monotonic()
    result: dict = {
        "scope": "Linux-exposed A7R3 eMMC user area and boot areas; not RPMB/OTP",
        "system_version": expected_version.decode("ascii", "replace"),
        "mode": mode,
        "passes": passes,
        "chunk_kib": chunk_kib,
        "temporary_camera_workspace_writes": mode == "tmpfs",
        "regions": regions,
        "target_regions": target_regions,
        "partitions_raw": initial["partitions"],
        "layout_raw": initial["layout"],
        "mounts_raw": mounts_res["output"],
        "reads": [],
        "comparisons": {},
        "completed": False,
    }
    save_manifest(out, result)

    chunk_bytes = chunk_kib * 1024
    try:
        if mode == "tmpfs":
            with tmpfs_staging(camera, chunk_bytes) as stage_ctx:
                result["staging"] = stage_ctx[2]
                save_manifest(out, result)
                for name in target_regions:
                    rows = [
                        _receive_pass(
                            camera, out, result, name, it, mode, stage_ctx, chunk_bytes, cancelled
                        )
                        for it in range(1, passes + 1)
                    ]
                    if passes == 2:
                        a, b = rows
                        result["comparisons"][name] = {
                            "identical": a["sha256"] == b["sha256"],
                            "differing_1MiB_chunks": [
                                idx
                                for idx, (x, y) in enumerate(
                                    zip(a["chunk_sha256_1MiB"], b["chunk_sha256_1MiB"])
                                )
                                if x != y
                            ],
                        }
                        if name in emmc.BOOT_AREA_NAMES and a["sha256"] != b["sha256"]:
                            raise RuntimeError(f"Boot-area double read mismatch on {name}")
        else:
            for name in target_regions:
                rows = [
                    _receive_pass(
                        camera, out, result, name, it, mode, None, chunk_bytes, cancelled
                    )
                    for it in range(1, passes + 1)
                ]
                if passes == 2:
                    a, b = rows
                    result["comparisons"][name] = {
                        "identical": a["sha256"] == b["sha256"],
                        "differing_1MiB_chunks": [
                            idx
                            for idx, (x, y) in enumerate(
                                zip(a["chunk_sha256_1MiB"], b["chunk_sha256_1MiB"])
                            )
                            if x != y
                        ],
                    }
                    if name in emmc.BOOT_AREA_NAMES and a["sha256"] != b["sha256"]:
                        raise RuntimeError(f"Boot-area double read mismatch on {name}")
        write_sums(out, result["reads"])
        result["completed"] = True
    except BackupCancelled:
        result["cancelled"] = True
        result["reason"] = "Owner cancelled at completed chunk boundary"
    except Exception as exc:
        result["error"] = repr(exc)
        raise
    finally:
        result["seconds"] = time.monotonic() - started
        for row in result["reads"]:
            if not row.get("complete"):
                row["partial_file"] = row["file"] + ".part"
        save_manifest(out, result)
        common.restore_tree_owner(out)
    return result


def dispatch(camera, request: dict, session: Path, write_mode: bool, cancelled=lambda: False) -> dict:
    """Server action dispatcher for ``raw-backup`` on the single active USB session."""
    passes = request.get("passes", 2)
    mode = request.get("mode", "tmpfs")
    chunk_kib = request.get("chunk_kib", 8192)
    regions = request.get("regions")
    expected = request.get("expect_version")
    expected_bytes = expected.encode("ascii") if expected else common.EXPECTED_VERSION

    if type(passes) is not int or passes not in (1, 2):
        raise ValueError("passes must be 1 or 2")
    if mode not in SUPPORTED_MODES:
        raise ValueError("mode must be tmpfs or filecontrol")
    if type(chunk_kib) is not int or chunk_kib not in SUPPORTED_CHUNK_KIB:
        raise ValueError("chunk_kib must be 512, 1024, 2048, 4096, or 8192")
    if regions is not None and (not isinstance(regions, list) or not all(isinstance(r, str) for r in regions)):
        raise ValueError("regions must be a list of region names")

    folder = Path(session) / (time.strftime("raw-backup-%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    folder.mkdir(mode=0o700)
    common.restore_owner(folder)

    result = run_backup(
        camera,
        folder,
        passes=passes,
        mode=mode,
        chunk_kib=chunk_kib,
        expected_version=expected_bytes,
        requested_regions=regions,
        cancelled=cancelled,
    )
    return {
        "action": "raw-backup",
        "backup_dir": str(folder),
        "completed": result["completed"],
        "cancelled": result.get("cancelled", False),
        "passes": passes,
        "mode": mode,
        "regions": result["regions"],
        "comparisons": result["comparisons"],
        "staging": result.get("staging"),
        "seconds": result.get("seconds"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="output directory (default: linux/backups/...)")
    parser.add_argument("--passes", type=int, default=2, choices=(1, 2))
    parser.add_argument("--mode", default="tmpfs", choices=SUPPORTED_MODES)
    parser.add_argument("--chunk-kib", type=int, default=8192, choices=SUPPORTED_CHUNK_KIB)
    parser.add_argument("--driver", default="libusb")
    parser.add_argument("--auto-driver", action="store_true")
    parser.add_argument("--force-model", action="store_true")
    parser.add_argument("--expect-version", default=common.EXPECTED_VERSION.decode("ascii"))
    args = parser.parse_args()

    out = args.out.resolve() if args.out else common.default_out("a7r3-raw-emmc-")
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    print("OUTPUT: " + str(out), flush=True)

    def callback(camera):
        camera.readHasp()
        camera.setTerminalEnable(True)
        try:
            common.drain(camera.dev, 0.5)
            res = run_backup(
                camera,
                out,
                passes=args.passes,
                mode=args.mode,
                chunk_kib=args.chunk_kib,
                expected_version=args.expect_version.encode("ascii"),
            )
            if not res.get("completed"):
                raise RuntimeError("raw backup did not complete")
        finally:
            camera.setTerminalEnable(False)

    common.connect(
        callback,
        driver=args.driver,
        auto_driver=args.auto_driver,
        force_model=args.force_model,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
