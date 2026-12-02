# A7R3 BootROM 串口注入真机打通记录（2026-11-29）

本文记录 ILCE-7RM3（A7R3，CXD90045，固件 v3.10）从 **BootROM 串口注入 → stage1 → USB fastboot → stage2 → eMMC 只读** 全链路在真机上首次跑通的发现、正确配置与可复现流程。

此前所有离线编译/ABI 校验均通过，但硬件注入从未成功；本次定位并修复了三个根因后打通。

---

## 1. 三个根因（关键发现）

### 1.1 串口与复位走 Multi 口专用脚，不是 USB-C D+/D−

CXD90045/CXD90057 同族 SoC 的 BootROM 串口启动，**载波 TX 与复位 RST 在 Multi 口（配件口）的专用引脚上**。USB-C 的 D+/D− 只是 USB 子集，不含串口与复位专用脚。

- 权威依据：`DavidBuchanan314/ILCE-7M4-RE` 仓库 `tools/uart_boot/uart_boot.ino`（`MULTI_*` 引脚接 Sony multi-port 连接器）与 `images/multi_pinout.png`（Multi 转接板 9 脚中，USB 子集 D+/D−/5V/GND 与串口 TX/RX、RST 专用脚分开）。
- 实测反证：把 GP27/GP28 接 USB-C D+(A6/B6)/D−(A7/B7) 时，D− 空闲 0V 无上拉（外接 1.5k 上拉后载波可摆到 1.6V，证明线好但接口错）；D+ 发 10µs 复位脉冲相机**从不重启**；冷启动亦不进 boot。

**正确接线：**

| Pico | 相机 Multi 口 | 说明 |
|---|---|---|
| GP28 | MULTI TX（专用串口脚） | 载波 + 记录发送 |
| GP27 | MULTI RST（专用复位脚） | 10µs 低脉冲真复位 |
| GND | Multi GND | 共地 |
| GP29 | MULTI RX（可选） | 控制台回读，需电平转换 |

电池**保持插入**，用复位法（不要冷启动拔电池）。

### 1.2 Multi TX 必须 push-pull，开漏会悬空丢数据

Multi 专用 TX 是相机的**高阻 UART 输入，没有上拉**（不像 USB D+ 自带 pull-up）。开漏（od）输出没人拉高 → 线悬空 → 记录残缺。参考仓库的 `uart_boot_poc.ino` / `uart_boot.ino` 在 Multi 上均用 push-pull。

- 固件：`fastboot/pico/firmware/zve10_pico_pp_reset/`（`serialboot_pp`，编译**不定义** `OPEN_DRAIN`），VERSION `zve10_uart_pp 16`。
- 旧 od 版 `zve10_pico_od_reset/`（VERSION `zve10_uart_od 15`）保留可回退；主机脚本握手同时接受 od15/pp16。

### 1.3 记录间隔必须 0.0144s，0.002s 会丢 entry

`--record-gap 0.002` 太紧，BootROM 来不及处理中间记录，`MEM_WRITE`/`SET_ENTRY` 被丢，关组时仅 flag0 → 灯码 **0x1001（0长1短）**。改用参考值 `--record-gap 0.0144` 后自证成功。

---

## 2. LED 灯码（长 = (code>>12)-1，短 = code&0xFFF）

| 长 | 短 | code | 含义 |
|---|---|---|---|
| 1 | 7 | `0x2007` | **自证成功**（ROM 错误路径不可能产生） |
| 0 | 1 | `0x1001` | 只有 flag0，未置 entry（丢 entry / 间隔太紧） |
| 1 | 2 | `0x2002` | token 不匹配 |
| 1 | 3 | `0x2003` | CRC 校验失败 |
| 1 | 4 | `0x2004` | 记录不完整 / 同步失败 / 字节超时 / len>0x1000 |
| 1 | 5 | `0x2005` | 跳转发生且入口返回 |
| 2 | 1 | `0x3001` | rx 超时 |
| 0 | 13 | `0x100D` | parity 错 |

数不清短闪用手机慢动作录像回放数。

---

## 3. 固件编译与烧录（push-pull 版）

```bash
# 需自行安装 arduino-cli 与 Arduino-Pico rp2040:rp2040 core（本次构建 6.3.0）
# 在仓库根目录执行；输出目录 fastboot/build/ 已 gitignore
arduino-cli compile --fqbn rp2040:rp2040:rpipico \
    --output-dir fastboot/build/pico-pp \
    fastboot/pico/firmware/zve10_pico_pp_reset
arduino-cli upload -p COM7 --fqbn rp2040:rp2040:rpipico \
    --input-dir fastboot/build/pico-pp
```

也可直接烧仓库已编译的 `fastboot/pico/firmware/zve10_pico_pp_reset.uf2`（BOOTSEL → 拷入 `RPI-RP2`）。

upload 会自动 1200bps 复位 → BOOTSEL(RPI-RP2) → 写 UF2 → 回 COM7，无需手动按 BOOTSEL。
握手确认：`FW b'zve10_uart_pp 16'`，status idle。

---

## 4. 主机侧链路（Windows）

### 4.1 pyusb 后端

设备枚举后绑 WinUSB（Android Bootloader Interface），但 pyusb 默认后端加载不到 libusb。解决：

```bash
python -m pip install libusb-package
```

`host/bootstrap.py` 已改为显式后端：
`_BACKEND = usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)`，并传给 `usb.core.find`。

### 4.2 枚举延迟 ~36s

stage1 注入后 USB fastboot（`18d1:4ee0`，serial `A7R3-fastboot`，Sony ILCE-7RM3）**约 36s 才枚举**。bootstrap 等待窗口需 `--seconds 90`（25s 会 miss）。

### 4.3 keepalive 与掉线

设备在位一段时间后会掉线：电源 MCU keepalive 超时断电，keepalive 由 **stage2** 承担。因此**注入后应尽快串联 bootstrap** 加载 stage2，不要隔几分钟再连。

### 4.4 `--usb-only` 的 -100 是哨兵不是失败

`--usb-only` 只验证交接、不碰 eMMC，此时 `emmc-init-rc=-100`（0xffffff9c）是「未执行」哨兵值。**不加 `--usb-only`** 才真初始化 eMMC。

---

## 5. 可复现命令链（只读，不写块）

```bash
# 1) 注入 stage1（复位法 + 电池在位 + Multi 口 + pp16 固件）
cd fastboot/pico
python -B inject_payload.py --port COM7 \
    --boot0 <path>/nflashaB0.read1.bin \
    --file ../stage1/build/fastboot.bin \
    --duration 6 --record-gap 0.0144

# 2) 立刻串联 bootstrap（等待 >=60s；只读诊断，不写块）
cd ../host
python -B bootstrap.py --seconds 90
```

自证（20B 桩）把 `--file ...` 换成 `--self-proof`，期望灯码 1长7短。

token 经 `--boot0` 从 boot0 备份 +0x200 本地读取（不打印、不落盘）。

---

## 6. 成功证据（本次实测）

```
running stage1 text/rodata verified; SHA256 aade8d1f...d96d22
version-bootloader: a7r3-stage2-flash-20261127
emmc-init: OKAY card ready
emmc-init-rc: 0x00000000
part-load-rc: 0x00000000
part-count:   0x0000001e        # 30 分区
mmc-last-cmd: 0x00000011        # CMD17 READ_SINGLE_BLOCK
mmc-last-r1:  0x00000900
mmc-ocr:      0xc0ff8080
block0-head:  3634323830302e31...   # "642800.1" SDM2 分区表魔数
partition-size:nflasha1: 0x007f0000
Stage2 checks finished in one USB handle; no flash performed.
```

---

## 7. 排障速查

| 症状 | 根因 | 处理 |
|---|---|---|
| 相机从不重启 | 复位接在 USB D+ | 改接 Multi RST（GP27） |
| 0长1短 (0x1001) | 丢 entry / record-gap 太紧 / od 悬空 | gap=0.0144；换 pp 固件 |
| 1长4短 (0x2004) | 组超时 / 记录不完整 | 减小载荷或调时序 |
| 1长2短 (0x2002) | token 错 | 核对 --boot0 来源 |
| Pico 掉线 WriteFile PermissionError 13 | 冷启动 VBUS 反灌 | 电池在位复位法；或隔离 VBUS |
| 纯载波测试报 starved | 固件 STARVE_MS=1200 看门狗 | 载波诊断无效，须喂记录 |
| pyusb find=None | 缺 libusb 后端 | pip install libusb-package + 显式后端 |
| bootstrap Device never appeared | 枚举延迟 ~36s / 窗口太短 | --seconds 90 |
| 设备过一会儿掉线 | keepalive 超时（stage2 未加载） | 注入后立刻串联 bootstrap |
| emmc-init-rc=-100 | --usb-only 未执行 eMMC | 去掉 --usb-only |

---

## 8. 安全与边界

- 本流程全程**只读**：bootstrap 不写块；eMMC 仅 init + 读分区表/块0。
- 注入仅写 eSRAM（0xFE020000），**易失**，断电即失，不碰 flash。
- 写/restore 流程有风险，需明确确认后才执行。
- VBUS 反灌只会致 Pico 掉线不会灌坏（Pico USB→VSYS 有肖特基保护）；稳态电池在位可避免瞬态。

---

## 9. 参考

- `DavidBuchanan314/ILCE-7M4-RE`：`tools/uart_boot/`、`tools/uart_boot_poc/`、`scripts/push_payload.py`、`images/multi_pinout.png`
- 本仓库：`fastboot/pico/PROTOCOL.md`、`fastboot/docs/hardware.zh-CN.md`、`fastboot/README.zh-CN.md`