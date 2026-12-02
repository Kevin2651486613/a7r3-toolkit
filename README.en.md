# Sony A7R3 (ILCE-7RM3 v3.10) Service-Mode Toolkit

**English** | [简体中文](README.md)

Standalone USB Service Mode (`Senser`) toolkit for the Sony A7R3 (`ILCE-7RM3`,
firmware `37113_08.2019110603`), covering preflight diagnostics, eMMC layout
and SDM2 inspection, guarded Backup property reads/writes, two-pass BootROM
extraction, two-pass full raw eMMC backup, and offline verification — without
requiring a Pico hardware injector.

**Rescue route**: `fastboot/` adds Pico BootROM serial injection → bare-metal
stage1/stage2 fastboot for partition readback and restore, validated on a real
ILCE-7RM3 v3.10 including a brick → rescue closed loop
([English](fastboot/README.en.md) · [简体中文](fastboot/README.md)).
Development and validation rules: [CONTRIBUTING.md](CONTRIBUTING.md).

> Use only on cameras you own or are authorized to service. This project is not
> affiliated with or endorsed by Sony.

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
    brick->rescue closed loop; see `fastboot/README.md`.
  - Raw eMMC images are Linux block-driver reads (not RPMB/OTP/eFuse or a
    validated restore image)

## License

SPDX-License-Identifier: GPL-3.0-or-later

**Our own code** in this repository (the linux/ host tools and the parts of
fastboot/ stage1+stage2+host+pico firmware and tools that we added or changed) is
licensed under the **GNU GPLv3** (see [LICENSE](LICENSE)).

This repository is an A7R3 port of
[dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)
(**MIT**, Copyright (c) 2026 dino2048); the upstream MIT notice is retained in
[licenses/MIT-zv-e10-toolkit.txt](licenses/MIT-zv-e10-toolkit.txt).
Vendored third-party components keep their own licenses (see [NOTICE.md](NOTICE.md)):
`linux/vendor/pmca` (MIT), `linux/win_driver/wdi-simple.exe` (LGPL-3.0, libwdi).
The bare-metal fastboot code inherited from `DavidBuchanan314/ILCE-7M4-RE` has no
clear upstream license statement — see [NOTICE.md](NOTICE.md) and
[licenses/ILCE-7M4-RE-payloads-fastboot-LICENSE.txt](licenses/ILCE-7M4-RE-payloads-fastboot-LICENSE.txt).

## Acknowledgements

- **[dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)** (MIT) —
  the direct upstream of this repository: the `linux/` service-mode host tools and
  the `fastboot/` two-stage bare-metal framework, Pico injector, ABI checks, sparse
  tooling and documentation structure all come from that project. We re-adapted
  them to the A7R3 BootROM entry, single-port DWC3, EMMC0, SDM2 16-partition layout
  and Darwin keepalive parameters, then validated on real hardware.
- **[nolan2628](https://github.com/nolan2628)**'s
  [Sony-ZVE-10-Camtool](https://github.com/nolan2628/Sony-ZVE-10-Camtool) and
  [ZVE10-Astra-Public](https://github.com/nolan2628/ZVE10-Astra-Public) —
  the ZV-E10 USB service-mode and injection tooling ecosystem; their third-party
  attribution list was also our cross-check source for these acknowledgements.
- **[DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE)** —
  origin of the BootROM stage1/stage2 DWC3 USB, SDHCI, register and I/O code
  inherited through the upstream port chain, and of the `serialboot.pio` injector program.
- **[cokeenet/zve10-qemu](https://github.com/cokeenet/zve10-qemu)** (MIT) —
  UART boot protocol, partition map and hardware reference.
- **[ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)** (MIT) —
  USB/Senser transport and handshake (a minimal subset is vendored here).
- **[pbatard/libwdi](https://github.com/pbatard/libwdi)** (LGPL-3.0) and
  **[libusb-win32](https://github.com/mcuee/libusb-win32)** — temporary Windows driver binding.
- **[earlephilhower/arduino-pico](https://github.com/earlephilhower/arduino-pico)** (LGPL-2.1) and
  **[raspberrypi/pico-sdk](https://github.com/raspberrypi/pico-sdk)** (BSD-3-Clause) —
  the Pico sender firmware build chain.
- **Sony's official `ILCE-7RM3` GPL kernel source release** — the basis for offline
  hardware-parameter cross-checks (not redistributed here; obtain it from Sony's
  open-source release page).

Reference projects carried over from the upstream acknowledgement chain:
[xyzhangxin/sony-a6700-powerful](https://github.com/xyzhangxin/sony-a6700-powerful) (GPL-3.0, Pico/CC method),
[ma1co/OpenMemories-Platform](https://github.com/ma1co/OpenMemories-Platform) (MIT, BootROM base address),
[YuuLuo/a7c2-service-preload](https://github.com/YuuLuo/a7c2-service-preload) and
[leogenot/sony-a7iv-feature-research](https://github.com/leogenot/sony-a7iv-feature-research) (MIT, service-mode research).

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
