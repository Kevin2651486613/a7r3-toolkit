# Contributing / development and validation

[Project README](README.en.md) · [linux route](linux/) · [fastboot route](fastboot/README.en.md)

Contributions are accepted under **GPL-3.0-or-later** (see [LICENSE](LICENSE)).
Vendored directories keep their own licenses (see [NOTICE.md](NOTICE.md)); do not
relicense `linux/vendor/pmca` or `linux/win_driver`. This repository is an A7R3
port of [dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)
(MIT): keep [licenses/MIT-zv-e10-toolkit.txt](licenses/MIT-zv-e10-toolkit.txt)
and the upstream attribution in [NOTICE.md](NOTICE.md) intact when merging
upstream changes, and keep the inherited-code caveat for
`DavidBuchanan314/ILCE-7M4-RE` (no clear upstream license grant).

## Two routes, one repository

- `linux/` — USB Service Mode (`Senser`) toolkit: preflight, eMMC/SDM2 inspection,
  guarded Backup property access, BootROM dump, two-pass raw eMMC backup, offline
  verification. This is how you **create the backup** the rescue route consumes.
- `fastboot/` — Pico BootROM serial injection → bare-metal stage1 (USB transport)
  → stage2 (eMMC + fastboot). This is how you **read back and restore** partitions.

## Environment

Python 3.10+ (validated on 3.14). Use a virtual environment per route:

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt          # linux route
.venv/bin/python -m pip install -r fastboot/requirements.txt # fastboot route
```

On Windows, `pyusb` needs an explicit libusb backend; `fastboot/host/bootstrap.py`
loads it through `libusb-package` when available and falls back to the default
backend otherwise. Hardware runs also need Android platform-tools `fastboot`.

## Offline checks (no camera, no Pico, no toolchain)

Run these before every commit; they are the minimum bar for a pull request.

```sh
# linux route: 20 unit tests + 24 terminal-server self-test checks
cd linux && python -B -m unittest discover -s tests

# fastboot route: C unit tests (partition/SDHCI/sparse/writer) + 21 Python tests
cd fastboot && python -B stage2/tests/run_tests.py

# published payload hashes and write-capability gating
cd fastboot && python -B tools/check_abi.py
```

`make -C fastboot check` and `make -C fastboot test` wrap the last two.

## Rebuilding payloads

`make -C fastboot build` needs `arm-none-eabi-gcc` **10.2.1** (GNU Arm Embedded
10-2020-q4-major) plus binutils; `python -B tools/check_abi.py --build --image`
additionally verifies the freshly built images against the fixed-address ABI.

stage1 and stage2 communicate through **fixed addresses and a fixed ABI**. After
any stage1 change you must re-run the ABI check and republish
`fastboot/prebuilt/*.bin`, `manifest.json` and `SHA256SUMS` together — never mix a
new stage1 with an old stage2. `tools/check_abi.py` pins the released stage1 hash
and refuses a writer-capable stage2 unless the caller explicitly opts in.

Pico firmware (only needed if you change the sender):

```sh
arduino-cli compile --fqbn rp2040:rp2040:rpipico \
  --output-dir build/pico-pp fastboot/pico/firmware/zve10_pico_pp_reset
```

Built with the Arduino-Pico `rp2040:rp2040` core 6.3.0. The A7R3 Multi port needs
the **push-pull** build (`zve10_uart_pp 16`); the open-drain variant floats on the
camera's high-impedance Multi TX input and drops records.

## Hardware validation protocol

Only ever test on a camera you own, and keep a verified two-pass backup first.

1. **Self-proof** (harmless LED stub, no payload writes):
   `pico/inject_payload.py --boot0 <nflashaB0.read1.bin> --self-proof --record-gap 0.0144`
   → expect 1 long + 7 short (`0x2007`).
2. **stage1 injection** → wait ≥60 s for USB enumeration (`18d1:4ee0`),
   `host/bootstrap.py --seconds 90`.
3. **Read-only diagnostics**: `fastboot devices`, `getvar all`, `oem partition`,
   `host/backup_compare.py`.
4. **Writes** only through `host/restore_rescue.py` (or an explicit `fastboot flash`)
   against your own backup, followed by OEM `fetch:` readback and SHA-256 comparison.

Record the model, firmware version, date and observed evidence in the relevant
`docs/*.md` when you validate something new. Real-machine lessons live in
`fastboot/docs/bringup.md` and `fastboot/docs/recovery.md`.

Hard rules learned on hardware:

- `--record-gap` must be **0.0144**; tighter gaps drop records (`0x1001`).
- Never write `nflashaB0/B1`, `nflasha3`, `nflasha4`, `nflasha7`, `nflasha15`
  without a backup; never touch boot0 or the partition table (the rescue entry
  depends on them).
- Do not reload stage2 into a running stage2; reset → reinject stage1 → reload.
- Reset with the battery in place; do not cold-pull the battery (VBUS backfeed
  drops the Pico).

## What must never be committed

Private or proprietary material is gitignored — keep it that way:

- `linux/session/`, `linux/backups/` — per-unit raw eMMC dumps, boot0/boot1,
  calibration, settings, certificates.
- `ref/` — Sony GPL kernel source, third-party tools, intermediate builds.
- Any Sony firmware binary or device dump (`*.bin`, `*.img`, `*.part`, `*.simg`),
  except our own `fastboot/prebuilt/*.bin`.
- `offline-verification.json`, `*-backup-property.json`, `SHA256SUMS` outside
  `fastboot/prebuilt/`, logs, local archives (`*.7z`, `*.zip`).

Before pushing, verify the tracked set:

```sh
git ls-files | grep -Ei "session/|backups/|^ref/|\.simg$|\.7z$"   # must be empty
git status --ignored --short | head -40
```

## Documentation

Docs come in bilingual pairs: **`X.md` is Chinese (the default GitHub renders),
`X.en.md` is English** — e.g. `README.md` / `README.en.md`,
`docs/recovery.md` / `docs/recovery.en.md`. Every pair carries a language
switcher on its first lines (`**简体中文** | [English](X.en.md)` and
`**English** | [简体中文](X.md)`); keep both sides pointing at each other, not at
themselves. A few documents are single-language (`fastboot/docs/bringup.md`,
`fastboot/pico/PROTOCOL.md` and `linux/win_driver/README.md` are Chinese;
`CONTRIBUTING.md` and `NOTICE.md` are English) — link to them with a language
note. Update both sides when behaviour changes, and prefer measured
evidence (sizes, hashes, timings, LED codes) over prose claims. Mark anything
not validated on hardware as such.