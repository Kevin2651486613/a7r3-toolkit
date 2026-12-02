# Sony A7R3 (ILCE-7RM3 v3.10) Service-Mode Toolkit

Standalone USB Service Mode (`Senser`) toolkit for the Sony A7R3 (`ILCE-7RM3`,
firmware `37113_08.2019110603`), covering preflight diagnostics, eMMC layout
and SDM2 inspection, guarded Backup property reads/writes, two-pass BootROM
extraction, two-pass full raw eMMC backup, and offline verification — without
requiring a Pico hardware injector.

**Rescue route**: `fastboot/` adds Pico BootROM serial injection → bare-metal
stage1/stage2 fastboot for partition readback and restore, validated on a real
ILCE-7RM3 v3.10 including a brick → rescue closed loop
([English](fastboot/README.md) · [简体中文](fastboot/README.zh-CN.md)).
Development and validation rules: [CONTRIBUTING.md](CONTRIBUTING.md).

## Layout

```text
linux/
  host/                     Terminal server/client, backup, BootROM, verify, driver tools
  helpers/bootrom-reader/   ARM Linux read-only /dev/mem helper (0xffff0000-0xffff5fff)
  vendor/pmca/              Vendored MIT Sony-PMCA-RE USB/Senser subset
  win_driver/               Bundled wdi-simple.exe (LGPL-3.0) for temporary libusb-win32
  examples/                 Verified A7R3 partition layout TSV (partitions.a7r3.sample.tsv)
  tests/                    Offline unit & mock-camera tests

fastboot/
  stage1/                   Bare-metal ARMv7-A USB transport + fastboot loader (6516 B)
  stage2/                   eMMC SDHCI + SDM2 + Darwin keepalive fastboot stage2 (7532 B)
  host/                     USB bootstrap, fetch comparison, offline/online recovery helpers
  pico/                     RP2040 Pico serial injector (--boot0 / --self-proof) + firmware
  prebuilt/                 ARM GCC 10.2.1 build pair, manifest.json, SHA256SUMS
```

## Prerequisites

- Python 3.10+ with `pyusb` and `pycryptodomex` (`pip install -r requirements.txt`)
- Camera USB Connection set to **Mass Storage** (`054C:0BFF`)
- On Windows, `libusb-win32` (`libusb0`) bound to `054C:0BFF` and `054C:0336`
  (managed via `python host/a7r3_win_driver.py status|install-msc|restore`)
- At least 6 GiB free disk space for a two-pass full eMMC backup

## Single-Session Workflow

Run from `linux/`:

```powershell
# 1. Start one persistent session
python -B .\host\a7r3_terminal_server.py --owner-authorized-exec --session-dir session\run-01 --idle-timeout 3600

# 2. Submit structured actions on the same session via --request-file
#    actions: preflight, emmc-info, sdm2-probe, backup-read, bootrom-dump,
#             raw-backup (recommended mode: "filecontrol"), close
```

On A7R3 v3.10, `mode: "filecontrol"` streams `/dev/nflasha`, `/dev/nflashaB0`,
and `/dev/nflashaB1` directly over `FileControl READ (0xff01)` using
length-delimited Senser framing (`a7r3_senser.py`) with zero camera-side writes
and no `tmpfs` staging pressure.

After submitting `close` and confirming `state=closed` and
`terminal_closed=true`, switch the camera off, wait for the access lamp to turn
off, unplug USB, and remove the battery for ~30 seconds to end the service
session cleanly.

## Offline Verification

```powershell
python -B .\host\a7r3_verify.py manifest --manifest <backup_dir>\manifest.json
python -B .\host\a7r3_verify.py sums --sums <backup_dir>\SHA256SUMS
python -B .\host\a7r3_verify.py slices --read1 <backup_dir>\nflasha.read1.bin --read2 <backup_dir>\nflasha.read2.bin --layout examples\partitions.a7r3.sample.tsv --json <backup_dir>\offline-verification.json
python -B .\host\a7r3_verify.py sdm2 --image <nflasha.read1.bin> --layout-out examples\partitions.a7r3.sample.tsv
```

## Hardware Validation (Windows, ILCE-7RM3 v3.10 `37113_08.2019110603`)

- **Validated on Windows 10/11 + ILCE-7RM3 v3.10**:
  - Single-session USB Service Mode (`054C:0BFF` -> `054C:0336`, length-delimited
    Senser framing, `StopSenser` skipped on exit)
  - Read-only `preflight` (`BusyBox v1.13.4`, `Linux 3.0.27_nl-rt106+`),
    `emmc-info` (`nflasha`: `1,954,545,664` B; `nflashaB0`: `4,194,304` B;
    `nflashaB1`: `4,194,304` B; `identity_available: false`), `sdm2-probe`
    (little-endian 32-bit word SDM2 `642800.1`, 30 entries / 16 active user
    partitions matching sysfs), and `backup-read` (`0x01070b2c`)
  - Two-pass 24 KiB BootROM dump (`0xffff0000-0xffff5fff`, 6 pages × 2 passes,
    `two_pass_match=true`, `helper_removed=true`, `SHA256SUMS` verified)
  - Two-pass full raw eMMC backup via `mode="filecontrol"` (`nflasha`,
    `nflashaB0`, `nflashaB1`, `1,962,934,272` B × 2 passes in `217.20 s`,
    ~`18.0-18.2 MiB/s` on `nflasha`, all 6 saved-file hashes verified on host
    disk, all 3 regions and all 16 logical partitions identical across passes)
  - Offline verification (`a7r3_verify.py` `manifest`, `sums`, `slices`, `sdm2`)
    and 20 offline unit tests + 24 server self-test checks
- **Not validated / known boundaries**:
  - `mode="tmpfs"` at `chunk_kib=8192` hit an `8364032 != 8388608` short chunk and
    `umount EBUSY` on the 112 MiB RAM A7R3; use `mode="filecontrol"` on A7R3 v3.10
  - `backup-write`, `a7r3_backup_files.py` live camera run, A7R3A, non-v3.10
    firmware, and macOS/Linux hosts are not validated here.
    Pico BootROM injection + bare-metal fastboot **have** been validated on a
    real ILCE-7RM3 v3.10 (2026-11-29), including partition write/readback and a
    brick->rescue closed loop; see `fastboot/README.zh-CN.md`.
  - Raw eMMC images are Linux block-driver reads (not RPMB/OTP/eFuse or a
    validated restore image)

## License

SPDX-License-Identifier: GPL-3.0-or-later

Original code in this repository (linux/ host tools, fastboot/ stage1+stage2+host+pico
firmware and tools) is licensed under the **GNU GPLv3** (see [LICENSE](LICENSE)).
Vendored third-party components keep their own licenses (see [NOTICE.md](NOTICE.md)):
`linux/vendor/pmca` (MIT), `linux/win_driver/wdi-simple.exe` (LGPL-3.0, libwdi).

## Release scope (what is NOT published)

- `linux/session/`, `linux/backups/`: per-unit private backups (raw eMMC dumps,
  boot0/boot1, calibration, settings, certificates). Local only, gitignored.
- `ref/`: local reference material (Sony GPL kernel source, third-party tools,
  intermediate Pico builds). Not redistributed.
- All Sony firmware binaries/dumps (partition slices, `*.simg`, drill scratch).
  Only our own compiled payloads (`fastboot/prebuilt/*.bin`, Pico `.uf2`) ship.
- `offline-verification.json`, `*-backup-property.json`, logs: machine-specific.

The rescue workflow consumes a backup you create yourself with the linux/ route;
no device images or Sony firmware are included in this repository.
