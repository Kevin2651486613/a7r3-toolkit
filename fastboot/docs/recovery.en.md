# User-partition recovery

[Bare-metal guide](../README.en.md) · [Wiring](hardware.en.md) · [简体中文](recovery.md)

Restore user partitions from trusted backups when Linux cannot boot. BootROM
injection, stage1 USB communication and eMMC access must still work. Partition
recovery has hardware validation records; the current script does not handle
boot0/boot1, partition tables or physical hardware faults.

## Preparation

1. While the camera boots, make and verify raw backups using the [Linux route](../../README.en.md). Keep both reads and hashes.
2. Generate `offline-verification.json` from both user-area reads and a checked partition layout using the commands below. It contains partition names, offsets, sizes and `read1_sha256`.
3. Install this route's Python dependencies and Android platform-tools. Put `fastboot` on PATH or pass `--fastboot /path/to/fastboot`.
4. Use the published `prebuilt/` pair. Host tools check full payload hashes and fingerprint the running stage1 before handoff.

## Generate the recovery report from Linux backups

Run from `linux/`. Check the sample layout against your camera's
`/proc/partitions` and `/sys/class/block` before using it; do not apply it to
other models or firmware without verifying offsets and capacities.

```sh
BACKUP=/path/to/backup
.venv/bin/python host/a7r3_verify.py manifest --manifest "$BACKUP/manifest.json"
.venv/bin/python host/a7r3_verify.py sums --sums "$BACKUP/SHA256SUMS"
.venv/bin/python host/a7r3_verify.py slices \
  --read1 "$BACKUP/nflasha.read1.bin" --read2 "$BACKUP/nflasha.read2.bin" \
  --layout examples/partitions.a7r3.sample.tsv --json "$BACKUP/offline-verification.json"
```

The first two checks should pass. The slice report records differences between
reads; decide which content is appropriate before restoring a changing writable
partition. Recovery defaults to read1 and checks its slice hashes. The manifest
and partition report serve different purposes and are not interchangeable.

## Prepare offline first

Run from `fastboot/`, using this route's `.venv/` interpreter.
Replace the backup path and choose partitions appropriate to the fault and backup.

```sh
.venv/bin/python host/restore_rescue.py \
  --backup-dir /path/to/backup --partitions nflasha3,nflasha7 \
  --prepare-only --out-dir /tmp/a7r3-recovery-prep
```

This slices the backup, creates sparse images and checks hashes without connecting
to a camera. It uses the included `tools/make_sparse.py`. Invalid ranges, lengths or hashes stop execution before any device access.

## Flash and read back

Wire the hardware and inject stage1, then run:

```sh
.venv/bin/python host/restore_rescue.py \
  --backup-dir /path/to/backup --partitions nflasha3,nflasha7
```

The script loads writable stage2, flashes the named partitions as sparse images,
and verifies readback. Check the results before rebooting. Long sessions have
been validated past the four-minute reset point, so larger restores can run in
one session (see the [fastboot README](../README.en.md)). The tool writes only
explicitly named user partitions and does not automatically reboot.

## Brick → rescue drill (A7R3 v3.10, 2026-11-29)

Partition roles and forbidden zones were cross-checked against the unit's own
SDM2 partition table, Sony's `ILCE-7RM3` GPL kernel source (`root=/dev/nflasha7`,
ext2 magic `0xEF53`) and observed behaviour. Absolute forbidden zones (never write
without a backup): `nflashaB0/B1`, `nflasha3`, `nflasha4`, `nflasha7`, `nflasha15`.
The drill was run under control **with a two-pass identical backup of this unit in
hand**; only user partitions were written, boot0 and the partition table were
never touched.

### Target selection

| Partition | Cold boot after zeroing | Persistent brick? | Reason |
| :--- | :--- | :--- | :--- |
| `nflasha5` (WBI) | self-heals | **no** | `WBI1` header magic + payload check; on failure it falls back to full initialization, and cold boot does not rebuild WBI |
| `nflasha4` (calibration) | behaviour varies | unsuitable | per-unit calibration, and observed to be rewritten (regenerated) by the firmware at runtime |
| `nflasha7` (rootfs) | **fails** | **yes (used)** | ext2 magic `0xEF53` invalid → mounting root fails, no fallback source |

All three zeroing forms of `nflasha5` (whole partition zeroed / valid header +
zeroed payload / header zeroed) self-healed on cold boot, so it was excluded.
After zeroing `nflasha7`, both cold and warm boot fail: only the RTOS viewfinder
works (`nflasha3` intact), Linux never comes up → watchdog reboot loop. This
confirms that in the dual-core architecture the RTOS does not depend on n7 while
Linux does.

### Protocol and evidence

1. Offline pre-slice: `restore_rescue.py --partitions nflasha7 --prepare-only` → slice SHA `1dc5c90230f2603e…` PASS.
2. Zero it: `make_sparse` all-zero 8 MiB → `fastboot flash nflasha7` → readback all zero (SHA `2daeb1f36095b44b…` == zero-8M).
3. Cold-boot observation: viewfinder only + periodic reboot = persistent brick confirmed.
4. Rescue: inject stage1 → `restore_rescue.py --partitions nflasha7` → readback SHA `1dc5c90230f2603e…` == backup → `fastboot reboot` → fully normal boot.

Side observations: after restoring `nflasha4`, a normal boot rewrites it
(readback ≠ backup) — runtime regeneration, so keep the live version instead of
reflashing the old backup. After restoring `nflasha5`, cold boot does not rebuild
it (readback == backup).

### Safety boundary

The rescue entry depends only on boot0 + the partition table + the physical Multi
serial/reset link. As long as those are intact, any user-partition brick can be
recovered by injection + restoring your backup. Unrecoverable cases (see the
[README](../README.en.md)): corrupted boot0/boot1, corrupted partition table, broken
physical link / power MCU / battery, physical eMMC failure, RPMB/OTP/eFuse, and a
backup whose firmware version does not match the live unit.
