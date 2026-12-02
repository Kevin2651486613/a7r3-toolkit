# Third-party notices

Original code in this repository is licensed under **GPL-3.0-or-later**
(see [LICENSE](LICENSE)). The components below are bundled or linked and keep
their own licenses. Nothing here is a Sony firmware image or a per-unit device
dump.

## Bundled in this repository

| Path | Component | License | License text |
|---|---|---|---|
| `linux/vendor/pmca/` | Minimal subset of [Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE), Copyright (c) 2015 ma1co | MIT | `linux/vendor/pmca/LICENSE-MIT.txt` |
| `linux/win_driver/wdi-simple.exe` | [libwdi](https://github.com/pbatard/libwdi) `v1.5.1` (`examples/wdi-simple.c`), statically built (MSYS2 MinGW64) | LGPL-3.0 | `linux/win_driver/LICENSE-LGPL-3.0.txt` |
| `fastboot/pico/firmware/zve10_pico_pp_reset.uf2` | Our own RP2040 sender firmware, compiled from `fastboot/pico/firmware/zve10_pico_pp_reset/` | GPL-3.0-or-later (sketch); linked core/SDK below | [LICENSE](LICENSE) |
| `fastboot/prebuilt/stage1.bin`, `stage2-flash.bin` | Our own bare-metal ARMv7-A payloads, compiled from `fastboot/stage1/`, `fastboot/stage2/` | GPL-3.0-or-later | [LICENSE](LICENSE) |

### libwdi / libusb-win32 (LGPL)

`wdi-simple.exe` embeds the [libusb-win32](https://github.com/mcuee/libusb-win32)
`v1.4.0.0` driver package (`libusb0.sys` / `libusb0.dll`), which contains
GPL-3.0 / LGPL-3.0 components. It is invoked as a separate command-line process
by our Python tools; no libwdi code is linked into them.

Corresponding source: the complete upstream sources for the exact versions used
are available from the two repositories above (`libwdi` tag `v1.5.1`,
`libusb-win32` release `v1.4.0.0`). The build recipe used for this binary is
documented in [`linux/win_driver/README.md`](linux/win_driver/README.md).

- Size: 1,560,339 bytes
- SHA-256: `53d32227ae79b757476f628e0703583df1c720ecb0216e7dd295a7ea496f91e8`

### RP2040 firmware build chain

The published `.uf2` is built from our own sketch with `arduino-cli` and the
[Arduino-Pico](https://github.com/earlephilhower/arduino-pico) core `6.3.0`
(LGPL-2.1), which bundles the [Raspberry Pi Pico SDK](https://github.com/raspberrypi/pico-sdk)
(BSD-3-Clause). Neither the core nor the SDK is redistributed here. The sketch,
its `serialboot.pio.h` and the exact build command are published in
[`fastboot/pico/README.md`](fastboot/pico/README.md) so the binary can be rebuilt
and relinked against any compatible core version.

- Size: 153,088 bytes
- SHA-256: `38927ef1e02b73bd7e5e4df048f87624b8c837c762bb4b85bafdbcb5599944f6`

### ARM payload hashes

See [`fastboot/prebuilt/SHA256SUMS`](fastboot/prebuilt/SHA256SUMS) and
[`fastboot/prebuilt/manifest.json`](fastboot/prebuilt/manifest.json)
(toolchain: `arm-none-eabi-gcc 10.2.1`, GNU Arm Embedded Toolchain 10-2020-q4-major).

## Installed by the user, not redistributed

- `pyusb` (BSD-3-Clause), `pycryptodomex` (BSD-2-Clause / public domain),
  `pyserial` (BSD-3-Clause) — see `requirements.txt` and `fastboot/requirements.txt`.
- `libusb-package` (bundles libusb 1.0 binaries, LGPL-2.1) — Windows/macOS pyusb backend.
- Android platform-tools `fastboot` (Apache-2.0) — used as an external CLI.
- `arduino-cli` (AGPL-3.0) and the Arduino-Pico core — only needed to rebuild the Pico firmware.
- ARM GNU toolchain / binutils — only needed to rebuild stage1/stage2.

## Referenced but excluded from publication

- Sony `ILCE-7RM3` GPL kernel source release (GPL-2.0): used offline to verify
  hardware parameters. Kept locally under `ref/`, not redistributed here; obtain
  it from Sony's open-source release page for your model.
- Sony firmware binaries, partition dumps, BootROM dumps, and per-unit backups
  (`linux/session/`, `linux/backups/`): private to each camera owner, gitignored.

"Sony", "ILCE" and "Raspberry Pi Pico" are trademarks of their respective owners.
This project is not affiliated with or endorsed by Sony.