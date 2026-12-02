# Sony A7R3 (ILCE-7RM3) Fastboot 工具（BootROM 注入启动）

**简体中文** | [English](README.en.md) · [项目首页](../README.md)

本目录为 **Sony A7R3（`ILCE-7RM3`，固件 v3.10 / `37113_08.2019110603`）** 移植的两级裸机 **fastboot 工具**。

> [!IMPORTANT]
> **验证状态（2026-11-29 实机闭环）**：已在 A7R3 v3.10 实机完成 Pico BootROM 注入自证（1长7短 0x2007）→ stage1 USB 枚举（`18d1:4ee0`/`A7R3-fastboot`）→ stage2 eMMC 只读诊断 → 分区写+回读校验 → **nflasha7 造砖→救砖闭环**→正常开机；3 轮跨重启原样回写稳定性循环全 PASS。
> 注入必须用 **push-pull pp16 固件 + Multi 口专用串口脚 + `--record-gap 0.0144`**；详见 [bringup 全记录](docs/bringup.md)。
> 所有 A7R3 硬件参数（BootROM `0xFFFF0D0A`、单端口 `USB3/OTG/DWC3` `0x010D0077=2`、`EMMC0 0xF0304000`、`SDM2` 16 分区、`Darwin SIO3/GPIO5/AUX5+0x44`、`READ_ADDR=0x20000800`）均已在离线阶段依据 A7R3 BootROM 转储、`nflashaB0`、`nflasha2/BACKUP.BIN`、`VMLINUX.BIN`、`nflasha15/CUsbSvc` 与 Sony 官方 `ILCE-7RM3` GPL 内核源码逐一核对，并经实机复核。

## 主要用途

- **救砖/分区恢复**：从已有备份写回受支持的用户分区；
- **分区读写**：`fetch`、raw/sparse `flash`；
- **长会话**：stage2 入口的保活读消除了约 4 分钟的自动复位；fastboot 会一直保持，直到主动重启或断电，大分区可一次完成。

## 两级执行关系

Pico 串口注入 `stage1` → stage1 建立 USB 通信 → 电脑端 `host/` 加载 `stage2` → 通过 fastboot 读取或写入 eMMC 分区。

- `stage1/`：[第一级源码](stage1/README.md)，负责 USB 传输、内存访问与程序加载。
- `stage2/`：[第二级源码](stage2/README.md)，复用 stage1 的 USB 接口，负责 eMMC 和 fastboot 命令。
- `host/` 在电脑上运行；`pico/` 包含 Pico 固件与电脑端串口注入工具。
- `Makefile` 统一提供 `make build`、`make check`、`make test` 和 `make clean`。

## 先准备什么

- RP2040 Pico，按 **Multi 口专用串口脚**接线：`GP28→Multi TX`、`GP27→Multi RST`、`GP29→Multi RX`、`GND→Multi GND`；相机装好电池、**电池在位**做复位。相机 USB-C **保持接电脑**（Multi 口注入无需换线）。接线与灯码见 [bringup](docs/bringup.md)。
- Pico 烧 **push-pull pp16** 固件（`pico/firmware/zve10_pico_pp_reset`，或已编译 UF2）。Multi TX 为相机高阻输入、无上拉，**开漏(od)版会悬空丢记录**，A7R3 必须用 pp 版。
- Python 3.10+、`pyusb`/`pyserial`/`libusb-package`（Windows pyusb 后端必需）、Android platform-tools 中的 `fastboot`。本路线不需要 Sony-PMCA-RE。

以下命令从仓库根目录进入 `fastboot/` 后执行。创建独立虚拟环境，并安装依赖：

```sh
cd fastboot
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

macOS 可用 Homebrew 安装 `libusb` 和 `android-platform-tools`。
使用正式镜像不需要 C 交叉编译器、ARM binutils 或 ELF 文件。

## 正式配套镜像（ARM GCC 10.2.1）

| 文件 | 大小 | 标识 / 用途 | 实机验证 |
|---|---:|---|---|
| `prebuilt/stage1.bin` | 6516 B | 串口注入；USB 传输与内存访问 | 是（2026-11-29 实机） |
| `prebuilt/stage2-flash.bin` | 7532 B | `a7r3-stage2-flash-20261127`（raw/sparse 读写） | 是（2026-11-29 实机写+回读+救砖） |

完整 SHA-256 见 [SHA256SUMS](prebuilt/SHA256SUMS)，版本与能力见 [manifest](prebuilt/manifest.json)。仓库不硬编码任何私有 `boot0+0x200` 匹配值；运行 `pico/inject_payload.py` 时请传入 `--boot0 <nflashaB0.read1.bin>`（本地仅在内存中校验 `crc32(V || C) == 0xFFFFFFFF`，不打印也不写入日志）。

## 实机验证流程（A7R3 v3.10，Multi 口）

```powershell
# 1. 无害闪灯桩自证物理路由（Multi 口；record-gap 必须 0.0144）
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --self-proof --duration 6 --record-gap 0.0144
# 看到 1 长 + 7 短（0x2007）= 自证成功

# 2. 注入正式 stage1（USB 保持接电脑，无需换线）
python -B pico/inject_payload.py --port COM7 `
  --boot0 path\to\nflashaB0.read1.bin `
  --file prebuilt/stage1.bin --duration 6 --record-gap 0.0144

# 3. 约 36 s 后枚举；加载 stage2 并只读诊断（等待窗口 >=60 s）
python -B host/bootstrap.py --seconds 90

# 4. 标准 fastboot CLI（只读命令）
fastboot devices
fastboot getvar all
fastboot oem partition
```

> 标准 `fastboot fetch` **不被 stage2 支持**；分区回读走 `host/backup_compare.py` /
> `host/restore_rescue.py` 内部的 OEM `fetch:` 命令。`--usb-only` 时 `emmc-init-rc=-100`
> 是"未执行"哨兵非失败。

离线自检命令：

```powershell
python -B tools/check_abi.py
python -B tools/check_abi.py --build --image
python -B stage2/tests/run_tests.py
```

内存访问命令见[内存与分区读取说明](docs/exploration.md)。
`host/backup_compare.py` 可将读取结果与自己的备份分区清单比较。

## 写入与恢复

按 [恢复流程](docs/recovery.md)准备清单、离线切片、刷入并回读。
读取与写入使用同一份 stage2。执行写入前，按恢复说明核对目标分区与备份。

`fastboot flash <分区> <镜像>` 会修改该分区；完成并核对读取结果后可用 `fastboot reboot` 重启。
恢复工具不会自动选择故障分区，也不提供测试图案演练入口。

救砖一条链（须持本机两遍一致备份）：
`pico/inject_payload.py --record-gap 0.0144` → `host/restore_rescue.py --partitions <名>`
→ 回读 SHA==备份 → `fastboot reboot`。造砖目标筛选与演练证据见 [recovery](docs/recovery.md)。

## 注意事项（实机教训）

- **禁区**：无备份严禁写 `nflashaB0/B1、nflasha3、nflasha4、nflasha7、nflasha15`；boot0/分区表始终不动（救砖入口依赖它们）。
- `--record-gap` 必须 **0.0144**；0.002 丢记录→灯码 0x1001。
- 注入后约 **36 s** 才枚举，等待窗口 ≥60 s；stage2 保活后无 ~4 分钟复位。
- **不要重复加载 stage2**（`oem peek` 报 `unknown cmd`）；复位→重注 stage1→再加载。
- **n4 会运行期再生**（恢复后正常开机回读≠备份属正常，保持 live）；**n5(WBI) 冷启动自愈**，做不出持久砖；**n7(rootfs) 才是持久砖目标**。
- 复位用**电池在位**法；勿冷启动拔电池（VBUS 反灌致 Pico 掉线）。
- 无 Multi 的机型（ZV-E10 族）串口走 typec D+/D− 且需换线/CH442E 切换；A7R3 有 Multi，**无需 MUX**。

## 范围与限制

- 长会话不再触发约 4 分钟的自动复位；fastboot 会一直保持，直到主动重启或断电，大分区读取/恢复可一次完成。
- stage1 串口注入上限 8168 B；stage2 暂存区 1 MiB，sparse 头部开销也计入传输大小。
- 提供 `fetch`、raw/sparse `flash`、`reboot`，不提供 `erase`；stage2 没有分区写保护。
- 恢复脚本支持 16 个用户分区，不处理 boot0/boot1 和分区表，不能覆盖所有变砖原因。
- 注入只写 SRAM；执行 `fastboot flash` 后才会写入 eMMC。
- 仓库不含设备镜像、BootROM 转储或可供通刷的 Sony 固件。

## 源码与开发

见 [开发与验证](../CONTRIBUTING.md)。stage1 位于 `stage1/`，stage2 位于 `stage2/`，电脑端工具位于 `host/`；`stage1/build/` 与 `stage2/build-flash/` 只用于本地构建，不随仓库发布。
修改 stage1 后必须重新检查固定地址 ABI，不能任意混用 stage2。

## 许可与上游

本目录中我们自己编写或修改的部分按 **GPL-3.0-or-later** 发布（见 [LICENSE](../LICENSE)）。
两级裸机框架、Pico 注入器、ABI 检查、sparse 工具与文档结构移植自
[dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)（**MIT**，Copyright (c) 2026 dino2048），
上游 MIT 声明原文保留在 [licenses/MIT-zv-e10-toolkit.txt](../licenses/MIT-zv-e10-toolkit.txt)。
其中 stage1/stage2 的 DWC3 USB、SDHCI、寄存器与 I/O 代码以及 `serialboot.pio` 经该移植链源自
[DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE)；该上游没有明确的许可授权，
我们不对这部分主张独占权利，再分发前请自行核对上游条款。完整第三方说明见 [NOTICE.md](../NOTICE.md)。
