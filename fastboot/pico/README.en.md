# Pico sender setup

[简体中文](README.md) · [Bare-metal guide](../README.en.md) · [Wiring](../docs/hardware.en.md)

Use an RP2040 Raspberry Pi Pico. For the A7R3 Multi port the validated sender is
the **push-pull** build `zve10_uart_pp 16`
(`firmware/zve10_pico_pp_reset/`): PIO/DMA carrier and record transmission,
push-pull Multi TX, GP27 reset. A prebuilt image is published as
[`firmware/zve10_pico_pp_reset.uf2`](firmware/zve10_pico_pp_reset.uf2).

## Build and install

Install `arduino-cli` and the Arduino-Pico `rp2040:rp2040` core (build checked
with core 6.3.0). From `fastboot/`:

```sh
arduino-cli compile --fqbn rp2040:rp2040:rpipico \
  --output-dir build/pico-pp pico/firmware/zve10_pico_pp_reset
```

Hold BOOTSEL while connecting the Pico to USB and copy the compiled UF2 to the
`RPI-RP2` volume, or let `arduino-cli upload -p COM7 --fqbn rp2040:rp2040:rpipico
--input-dir build/pico-pp` do the 1200-baud reset for you. Keep
`serialboot.pio.h` alongside the `.pio` file: it is a required source header.

The legacy open-drain sketch `firmware/zve10_pico_od_reset/` (`zve10_uart_od 15`,
built with `--build-property build.extra_flags=-DOPEN_DRAIN`) is kept for
reference only. The A7R3 Multi TX pin is a high-impedance camera UART input with
no pull-up, so an open-drain output floats and drops records — use the pp build.

## Inspect and use (A7R3 Multi port, validated 2026-11-29)

Wiring: `GP28 → Multi TX`, `GP27 → Multi RST`, `GP29 → Multi RX`,
`GND → Multi GND`. Battery in place, camera USB-C **stays connected to the PC**
(no cable swap on the Multi route).

```powershell
python -B pico/inspect_pico.py --port COM7

# harmless LED stub: expect 1 long + 7 short (0x2007)
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --self-proof --duration 6 --record-gap 0.0144

# real stage1 (enumerates as 18d1:4ee0 after ~36 s)
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --file prebuilt/stage1.bin --duration 6 --record-gap 0.0144
```

Replace the serial port. `--record-gap` defaults to **0.0144**; tighter gaps drop
records and yield LED `0x1001`. Injection checks the firmware version and the
idle state (pins high-Z, no pulls, no pending blob). The unlock token is read
from your own boot0 backup at `+0x200` and verified in memory only
(`crc32(V || C) == 0xFFFFFFFF`); it is never printed or logged.

See [wiring](../docs/hardware.en.md), the [full bring-up record](../docs/bringup.md) (Chinese)
and [the protocol](PROTOCOL.md) for record encoding.