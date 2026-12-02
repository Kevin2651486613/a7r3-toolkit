# Pico 发送端准备

[English](README.md) · [裸机入口](../README.zh-CN.md) · [接线](../docs/hardware.zh-CN.md)

使用 RP2040 Raspberry Pi Pico。A7R3 Multi 口已实机验证的发送固件是
**push-pull 版** `zve10_uart_pp 16`（`firmware/zve10_pico_pp_reset/`）：
PIO/DMA 载波与记录发送、推挽 Multi TX、GP27 复位。
已编译镜像随仓库发布：[`firmware/zve10_pico_pp_reset.uf2`](firmware/zve10_pico_pp_reset.uf2)。

## 构建与安装

需要 `arduino-cli` 和 Arduino-Pico 的 `rp2040:rp2040` core（本次构建使用 6.3.0）。
在 `fastboot/` 目录执行：

```sh
arduino-cli compile --fqbn rp2040:rp2040:rpipico \
  --output-dir build/pico-pp pico/firmware/zve10_pico_pp_reset
```

按住 BOOTSEL 接入 USB，把编译出的 UF2 拷入 `RPI-RP2` 磁盘；或直接
`arduino-cli upload -p COM7 --fqbn rp2040:rp2040:rpipico --input-dir build/pico-pp`
（自动 1200bps 复位进 BOOTSEL）。固件目录里的 `serialboot.pio.h` 是与 `.pio`
对应、构建所需的源代码头文件，应一起保留。

旧的开漏版 `firmware/zve10_pico_od_reset/`（`zve10_uart_od 15`，编译带
`--build-property build.extra_flags=-DOPEN_DRAIN`）仅作参考保留：A7R3 的
Multi TX 是相机高阻 UART 输入、无上拉，开漏输出会悬空丢记录，**必须用 pp 版**。

## 检查与使用（A7R3 Multi 口，2026-11-29 实机验证）

接线：`GP28 → Multi TX`、`GP27 → Multi RST`、`GP29 → Multi RX`、`GND → Multi GND`。
电池在位，相机 USB-C **保持接电脑**（Multi 路线无需换线）。

```powershell
python -B pico/inspect_pico.py --port COM7

# 无害闪灯桩自证：期望 1 长 + 7 短（0x2007）
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --self-proof --duration 6 --record-gap 0.0144

# 正式 stage1（约 36 s 后枚举为 18d1:4ee0）
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --file prebuilt/stage1.bin --duration 6 --record-gap 0.0144
```

串口名替换为实际设备。`--record-gap` 默认 **0.0144**，调紧会丢记录并得到灯码
`0x1001`。注入工具会检查固件版本与空闲状态（引脚高阻、无上下拉、无待发 blob）。
解锁 token 从你自己的 boot0 备份 `+0x200` 读取，仅在内存中校验
`crc32(V || C) == 0xFFFFFFFF`，不打印也不写日志。

线序见[硬件接线](../docs/hardware.zh-CN.md)，完整上机记录见
[bringup](../docs/bringup.zh-CN.md)，记录格式见[协议](PROTOCOL.md)。