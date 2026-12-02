# Sony A7R3（ILCE-7RM3 v3.10）服务模式工具包

**简体中文** | [English](README.en.md)

面向 **Sony A7R3（`ILCE-7RM3`，固件 `37113_08.2019110603`）** 的独立 USB 服务模式（`Senser`）工具包：
预检诊断、eMMC 布局与 SDM2 检查、受门禁保护的 Backup 属性读写、两遍 BootROM 提取、
两遍完整 raw eMMC 备份，以及离线校验——**不需要 Pico 硬件注入器**。

**救砖路线**：`fastboot/` 提供 Pico BootROM 串口注入 → 裸机 stage1/stage2 fastboot，
用于分区回读与恢复，已在 ILCE-7RM3 v3.10 实机完成**造砖→救砖闭环**
（[中文](fastboot/README.md) · [English](fastboot/README.en.md)）。
开发与验证规则见 [CONTRIBUTING.md](CONTRIBUTING.md)。

> 只在你自己拥有或获机主授权维修的相机上使用。本项目与 Sony 无隶属关系，也未获其背书。

## 目录结构

```text
linux/
  host/                     终端服务端/客户端、备份、BootROM、校验、驱动工具
  helpers/bootrom-reader/   ARM Linux 只读 /dev/mem 助手（0xffff0000-0xffff5fff）
  vendor/pmca/              内置的 MIT Sony-PMCA-RE USB/Senser 子集
  win_driver/               内置 wdi-simple.exe（LGPL-3.0），临时绑定 libusb-win32
  examples/                 已验证的 A7R3 分区布局 TSV（partitions.a7r3.sample.tsv）
  tests/                    离线单元测试与模拟相机测试

fastboot/
  stage1/                   裸机 ARMv7-A USB 传输 + fastboot 加载器（6516 B）
  stage2/                   eMMC SDHCI + SDM2 + Darwin 保活 fastboot 第二级（7532 B）
  host/                     USB 引导、回读比较、离线/在线恢复助手
  pico/                     RP2040 Pico 串口注入器（--boot0 / --self-proof）+ 固件
  prebuilt/                 ARM GCC 10.2.1 配套镜像、manifest.json、SHA256SUMS
```

## 前置条件

- Python 3.10+，安装 `pyusb` 与 `pycryptodomex`（`pip install -r requirements.txt`）
- 相机 USB 连接设为 **Mass Storage**（`054C:0BFF`）
- Windows 上需把 `libusb-win32`（`libusb0`）绑定到 `054C:0BFF` 与 `054C:0336`
  （用 `python host/a7r3_win_driver.py status|install-msc|restore` 管理）
- 两遍完整 eMMC 备份至少需要 6 GiB 空闲磁盘

## 单会话工作流

在 `linux/` 目录执行：

```powershell
# 1. 启动一个持久会话
python -B .\host\a7r3_terminal_server.py --owner-authorized-exec --session-dir session\run-01 --idle-timeout 3600

# 2. 通过 --request-file 在同一会话上提交结构化动作
#    动作：preflight、emmc-info、sdm2-probe、backup-read、bootrom-dump、
#          raw-backup（推荐 mode: "filecontrol"）、close
```

在 A7R3 v3.10 上，`mode: "filecontrol"` 用长度定界的 Senser 帧（`a7r3_senser.py`）
通过 `FileControl READ (0xff01)` 直接流式读取 `/dev/nflasha`、`/dev/nflashaB0`、
`/dev/nflashaB1`，**相机侧零写入**，也没有 `tmpfs` 暂存压力。

提交 `close` 并确认 `state=closed`、`terminal_closed=true` 后，关闭相机、
等访问灯熄灭、拔掉 USB，再取出电池约 30 秒，干净地结束服务会话。

## 离线校验

```powershell
python -B .\host\a7r3_verify.py manifest --manifest <backup_dir>\manifest.json
python -B .\host\a7r3_verify.py sums --sums <backup_dir>\SHA256SUMS
python -B .\host\a7r3_verify.py slices --read1 <backup_dir>\nflasha.read1.bin --read2 <backup_dir>\nflasha.read2.bin --layout examples\partitions.a7r3.sample.tsv --json <backup_dir>\offline-verification.json
python -B .\host\a7r3_verify.py sdm2 --image <nflasha.read1.bin> --layout-out examples\partitions.a7r3.sample.tsv
```

## 实机验证（Windows，ILCE-7RM3 v3.10 `37113_08.2019110603`）

- **已在 Windows 10/11 + ILCE-7RM3 v3.10 验证**：
  - 单会话 USB 服务模式（`054C:0BFF` -> `054C:0336`，长度定界 Senser 帧，
    退出时跳过 `StopSenser`）
  - 只读 `preflight`（`BusyBox v1.13.4`、`Linux 3.0.27_nl-rt106+`）、
    `emmc-info`（`nflasha`：`1,954,545,664` B；`nflashaB0`：`4,194,304` B；
    `nflashaB1`：`4,194,304` B；`identity_available: false`）、`sdm2-probe`
    （小端 32 位字 SDM2 `642800.1`，30 条目 / 16 个活跃用户分区，与 sysfs 一致）、
    `backup-read`（`0x01070b2c`）
  - 两遍 24 KiB BootROM 转储（`0xffff0000-0xffff5fff`，6 页 × 2 遍，
    `two_pass_match=true`、`helper_removed=true`、`SHA256SUMS` 已校验）
  - `mode="filecontrol"` 两遍完整 raw eMMC 备份（`nflasha`、`nflashaB0`、`nflashaB1`，
    `1,962,934,272` B × 2 遍，用时 `217.20 s`，`nflasha` 约 `18.0-18.2 MiB/s`；
    6 个落盘文件哈希全部在主机侧复核，3 个区域与 16 个逻辑分区两遍完全一致）
  - 离线校验（`a7r3_verify.py` 的 `manifest`、`sums`、`slices`、`sdm2`），
    以及 20 个离线单元测试 + 24 项服务端自检
- **未验证 / 已知边界**：
  - `mode="tmpfs"` 在 `chunk_kib=8192` 时出现 `8364032 != 8388608` 短块与
    `umount EBUSY`（A7R3 只有 112 MiB RAM）；A7R3 v3.10 请用 `mode="filecontrol"`
  - `backup-write`、`a7r3_backup_files.py` 实机运行、A7R3A、非 v3.10 固件、
    macOS/Linux 主机均未在此验证。
    Pico BootROM 注入 + 裸机 fastboot **已**在 ILCE-7RM3 v3.10 实机验证
    （2026-11-29），含分区写+回读与造砖→救砖闭环，见
    [fastboot 中文说明](fastboot/README.md)。
  - raw eMMC 镜像是 Linux 块驱动读取结果（不含 RPMB/OTP/eFuse，也不是已验证的恢复镜像）

## 许可

SPDX-License-Identifier: GPL-3.0-or-later

本仓库**自有代码**（linux/ 主机工具、fastboot/ stage1+stage2+host+pico 固件与工具中
我们新增和修改的部分）采用 **GNU GPLv3**（见 [LICENSE](LICENSE)）。

本仓库是 [dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)
（**MIT**，Copyright (c) 2026 dino2048）的 A7R3 移植，上游 MIT 声明全文保留在
[licenses/MIT-zv-e10-toolkit.txt](licenses/MIT-zv-e10-toolkit.txt)。
内置第三方组件保留各自许可（见 [NOTICE.md](NOTICE.md)）：
`linux/vendor/pmca`（MIT）、`linux/win_driver/wdi-simple.exe`（LGPL-3.0，libwdi）。
继承自 `DavidBuchanan314/ILCE-7M4-RE` 的裸机 fastboot 代码上游许可声明不明确，
详见 [NOTICE.md](NOTICE.md) 与
[licenses/ILCE-7M4-RE-payloads-fastboot-LICENSE.txt](licenses/ILCE-7M4-RE-payloads-fastboot-LICENSE.txt)。

## 致谢

- **[dino2048/zv-e10-toolkit](https://github.com/dino2048/zv-e10-toolkit)**（MIT）——
  本仓库的直接上游：`linux/` 服务模式主机工具与 `fastboot/` 两级裸机框架、Pico 注入器、
  ABI 校验、sparse 工具与文档结构均源自该项目，我们按 A7R3 的 BootROM 入口、
  单端口 DWC3、EMMC0、SDM2 16 分区与 Darwin 保活参数重新适配并实机验证。
- **[nolan2628](https://github.com/nolan2628)** 的
  [Sony-ZVE-10-Camtool](https://github.com/nolan2628/Sony-ZVE-10-Camtool) 与
  [ZVE10-Astra-Public](https://github.com/nolan2628/ZVE10-Astra-Public)——
  ZV-E10 USB 服务模式与注入工具链生态，其第三方署名清单也是本仓库致谢的核对来源。
- **[DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE)**——
  经上游移植链继承的 BootROM stage1/stage2 DWC3 USB、SDHCI、寄存器与 I/O 实现，
  以及 `serialboot.pio` 串口注入 PIO 程序的最初来源。
- **[cokeenet/zve10-qemu](https://github.com/cokeenet/zve10-qemu)**（MIT）——
  UART boot 协议、分区图与硬件参考资料。
- **[ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE)**（MIT）——
  USB/Senser 传输与握手实现（本仓库内置其最小子集）。
- **[pbatard/libwdi](https://github.com/pbatard/libwdi)**（LGPL-3.0）与
  **[libusb-win32](https://github.com/mcuee/libusb-win32)**——Windows 临时驱动绑定。
- **[earlephilhower/arduino-pico](https://github.com/earlephilhower/arduino-pico)**（LGPL-2.1）与
  **[raspberrypi/pico-sdk](https://github.com/raspberrypi/pico-sdk)**（BSD-3-Clause）——
  Pico 发送固件的构建链。
- **Sony 官方 `ILCE-7RM3` GPL 内核源码发布**——离线核对硬件参数的依据
  （未随仓库再分发，请自行从 Sony 开源发布页获取）。

沿上游致谢链一并保留的参考项目：
[xyzhangxin/sony-a6700-powerful](https://github.com/xyzhangxin/sony-a6700-powerful)（GPL-3.0，Pico/CC 方法）、
[ma1co/OpenMemories-Platform](https://github.com/ma1co/OpenMemories-Platform)（MIT，BootROM 基址）、
[YuuLuo/a7c2-service-preload](https://github.com/YuuLuo/a7c2-service-preload) 与
[leogenot/sony-a7iv-feature-research](https://github.com/leogenot/sony-a7iv-feature-research)（MIT，服务模式研究）。

## 发布范围（不公开的内容）

- `linux/session/`、`linux/backups/`：逐机私有备份（raw eMMC 转储、boot0/boot1、
  标定、设置、证书）。仅保留在本地，已 gitignore。
- `ref/`：本地参考资料（Sony GPL 内核源码、第三方工具、Pico 中间构建产物）。不再分发。
- 所有 Sony 固件二进制/转储（分区切片、`*.simg`、演练 scratch）。
  随仓库发布的只有我们自己编译的 payload（`fastboot/prebuilt/*.bin`、Pico `.uf2`）。
- `offline-verification.json`、`*-backup-property.json`、日志：与具体机器绑定。

救砖流程消耗的是**你自己用 linux/ 路线做出来的备份**；
本仓库不含任何设备镜像或 Sony 固件。