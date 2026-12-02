# Sony A7R3 (ILCE-7RM3) Fastboot Toolkit (BootROM Bootstrap)

**English** | [简体中文](README.md) · [Project home](../README.en.md)

Port of the CXD90045 two-stage bare-metal fastboot toolkit for the **Sony A7R3 (`ILCE-7RM3`, firmware v3.10 / `37113_08.2019110603`)**.

> [!IMPORTANT]
> **Validation status (2026-11-29, real hardware closed loop)**: on an A7R3 v3.10 we completed Pico BootROM injection self-proof (1 long + 7 short, `0x2007`) → stage1 USB enumeration (`18d1:4ee0` / `A7R3-fastboot`) → stage2 read-only eMMC diagnostics → partition write + readback verification → **nflasha7 brick → rescue closed loop** → normal boot. Three cross-reboot write/readback stability cycles all PASS.
> Injection requires the **push-pull pp16 firmware + the Multi-port dedicated serial pins + `--record-gap 0.0144`**; see the [full bring-up record](docs/bringup.md) (Chinese).
> All A7R3 hardware parameters (`BootROM 0xFFFF0D0A`, single-port `USB3/OTG/DWC3` `0x010D0077=2`, `EMMC0 0xF0304000`, `SDM2` 16 partitions, `Darwin SIO3/GPIO5/AUX5+0x44`, `READ_ADDR=0x20000800`) were cross-checked offline against the A7R3 BootROM dump, `nflashaB0`, `nflasha2/BACKUP.BIN`, `VMLINUX.BIN`, `nflasha15/CUsbSvc` and Sony's official `ILCE-7RM3` GPL kernel source, then re-confirmed on hardware.

## What it is for

- **Rescue / partition restore**: write back supported user partitions from a backup you made yourself.
- **Partition read/write**: `fetch`, raw/sparse `flash`.
- **Long sessions**: the keepalive read at stage2 entry removes the ~4-minute auto-reset; fastboot stays up until you reboot or cut power, so large partitions finish in one pass.

## Two-stage architecture

Pico serial-injects `stage1` → stage1 brings up USB → the PC-side `host/` loads `stage2` → read or write eMMC partitions over fastboot.

1. `stage1/` (`6516 B <= 8168 B` BootROM limit): injected into eSRAM (`0xFE020000`, Thumb entry `0xFE020001`), brings up USB PHY + DWC3, enumerates as `18d1:4ee0` (`A7R3-fastboot`), exports fixed-address USB/reset/LED callbacks. [Source](stage1/README.md).
2. `stage2/` (`7532 B <= 65536 B`): uploaded over USB by `host/bootstrap.py` to `0xFE300000` (`0xFE300001` Thumb), runs the one-shot Darwin power-MCU keepalive read (`cmd 0x16` @ `0x20000800` via `SIO3`/`GPIO5`/`AUX5`), initializes eMMC0 SDHCI (`0xF0304000`), parses SDM2 partitions, and provides raw/sparse `flash`, OEM `fetch:`, `oem partition`, `oem read-block` and `reboot`. [Source](stage2/README.md).

`host/` runs on the PC; `pico/` holds the Pico firmware and the PC-side serial injector. `Makefile` provides `make build`, `make check`, `make test`, `make clean`.

## Prerequisites

- RP2040 Pico wired to the **Multi-port dedicated serial pins**: `GP28 → Multi TX`, `GP27 → Multi RST`, `GP29 → Multi RX`, `GND → Multi GND`. Battery installed and **in place** during reset. The camera USB-C **stays connected to the PC** (no cable swap on the Multi route). Wiring and LED codes: [bring-up](docs/bringup.md) (Chinese).
- Pico flashed with the **push-pull pp16** firmware (`pico/firmware/zve10_pico_pp_reset`, or the published UF2). Multi TX is a high-impedance camera input with no pull-up, so the **open-drain (od) build floats and drops records** — A7R3 must use pp.
- Python 3.10+, `pyusb` / `pyserial` / `libusb-package` (required pyusb backend on Windows), and `fastboot` from Android platform-tools. This route does not need Sony-PMCA-RE.

Run the commands below from `fastboot/`. Create a virtual environment and install dependencies:

```sh
cd fastboot
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

On macOS, Homebrew can provide `libusb` and `android-platform-tools`. Using the published images needs no C cross-compiler, ARM binutils or ELF files.

## Prebuilt release pair (ARM GCC 10.2.1)

| Artifact | Size | Identity / Purpose | Hardware validated |
|---|---:|---|---|
| `prebuilt/stage1.bin` | 6516 B | Serial injection; USB transport & memory access | Yes (2026-11-29, real camera) |
| `prebuilt/stage2-flash.bin` | 7532 B | `a7r3-stage2-flash-20261127` (raw/sparse read-write) | Yes (write + readback + rescue) |

Full SHA-256: [SHA256SUMS](prebuilt/SHA256SUMS); version and capabilities: [manifest](prebuilt/manifest.json). No private per-unit `boot0+0x200` match value is hardcoded: pass `--boot0 <nflashaB0.read1.bin>` to `pico/inject_payload.py` (verified in memory only via `crc32(V || C) == 0xFFFFFFFF`, never printed or logged).

## Validated hardware workflow (A7R3 v3.10, Multi port)

```powershell
# 1. Harmless LED stub self-proves the physical route (record-gap MUST be 0.0144)
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --self-proof --duration 6 --record-gap 0.0144
# 1 long + 7 short (0x2007) = self-proof success

# 2. Inject the real stage1 (USB stays on the PC, no cable swap)
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --file prebuilt/stage1.bin --duration 6 --record-gap 0.0144

# 3. Enumeration after ~36 s; load stage2 and run read-only diagnostics (wait >= 60 s)
python -B host/bootstrap.py --seconds 90

# 4. Standard fastboot CLI (read-only commands)
fastboot devices
fastboot getvar all
fastboot oem partition
```

> Standard `fastboot fetch` is **not supported by stage2**; partition readback goes through the OEM `fetch:` command inside `host/backup_compare.py` / `host/restore_rescue.py`. With `--usb-only`, `emmc-init-rc=-100` is a "not executed" sentinel, not a failure.

Offline self-checks:

```powershell
python -B tools/check_abi.py
python -B tools/check_abi.py --build --image
python -B stage2/tests/run_tests.py
```

Memory-access commands: [memory & partition reads](docs/exploration.en.md). `host/backup_compare.py` compares readback against your own backup partition manifest.

## Writing and recovery

Prepare the manifest, offline slices, flash and readback per the [recovery guide](docs/recovery.en.md). Reads and writes use the same stage2. Before writing, check the target partition against your backup as the recovery guide describes.

`fastboot flash <partition> <image>` modifies that partition; after verifying the readback you can `fastboot reboot`. The recovery tools never pick a failed partition for you and provide no test-pattern drill entry point.

Rescue chain (requires your own two-pass identical backup):
`pico/inject_payload.py --record-gap 0.0144` → `host/restore_rescue.py --partitions <name>` → readback SHA == backup → `fastboot reboot`. Brick-target selection and drill evidence: [recovery](docs/recovery.en.md).

## Cautions (lessons from real hardware)

- **Forbidden zones**: never write `nflashaB0/B1`, `nflasha3`, `nflasha4`, `nflasha7`, `nflasha15` without a backup; never touch boot0 or the partition table (the rescue entry depends on them).
- `--record-gap` must be **0.0144**; 0.002 drops records → LED `0x1001`.
- Enumeration takes ~**36 s** after injection; use a wait window ≥60 s. With stage2 keepalive there is no ~4-minute reset.
- **Do not reload stage2** into a running stage2 (`oem peek` reports `unknown cmd`); reset → reinject stage1 → load again.
- **n4 regenerates at runtime** (readback ≠ backup after a normal boot is expected; keep the live version). **n5 (WBI) self-heals on cold boot**, so it cannot produce a persistent brick. **n7 (rootfs) is the persistent-brick target.**
- Reset with the **battery in place**; do not cold-pull the battery (VBUS backfeed drops the Pico).
- Bodies without a Multi port (ZV-E10 family) run the boot serial over typec D+/D− and need a cable swap or a CH442E MUX; the A7R3 has Multi, so **no MUX is needed**.

## Scope and limits

- Long sessions no longer trigger the ~4-minute auto-reset; fastboot stays up until you reboot or cut power, so large reads/restores finish in one pass.
- stage1 serial injection limit is 8168 B; the stage2 staging area is 1 MiB and sparse header overhead counts toward the transfer size.
- Provides `fetch`, raw/sparse `flash` and `reboot`; no `erase`. stage2 has no partition write protection.
- The recovery scripts cover the 16 user partitions; they do not handle boot0/boot1 or the partition table and cannot cover every brick cause.
- Injection writes SRAM only; eMMC is written only after you run `fastboot flash`.
- The repository contains no device images, BootROM dumps or cross-flashable Sony firmware.

## Source and development

See [development and validation](../CONTRIBUTING.md). stage1 lives in `stage1/`, stage2 in `stage2/`, PC-side tools in `host/`; `stage1/build/` and `stage2/build-flash/` are local build output and are not published. After any stage1 change you must re-check the fixed-address ABI — stage2 images cannot be mixed arbitrarily.

## License and upstream

Our own additions and changes in this directory are **GPL-3.0-or-later**
(see [LICENSE](../LICENSE)). The two-stage bare-metal framework, Pico injector,
ABI checks, sparse tooling and documentation structure are ported from
[dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)
(**MIT**, Copyright (c) 2026 dino2048); the upstream MIT notice is retained
verbatim in [licenses/MIT-zv-e10-toolkit.txt](../licenses/MIT-zv-e10-toolkit.txt).
Through that port chain, the stage1/stage2 DWC3 USB, SDHCI, register and I/O code
and `serialboot.pio` originate from
[DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE),
which carries no clear upstream license grant. We claim no exclusive rights over
that inherited code; review the upstream terms yourself before redistributing it.
Full third-party details: [NOTICE.md](../NOTICE.md).