# 用户分区恢复

[裸机入口](../README.md) · [硬件接线](hardware.md) · [English](recovery.en.md)

当 Linux 无法启动、BootROM 串口注入和 USB 通信仍可用时，可以通过裸机程序从已有备份恢复受支持的用户分区。
前提是串口注入、stage1 USB 通信及 eMMC 访问仍可工作。这条路线已有分区恢复实机记录；
当前脚本不处理 boot0/boot1、分区表和物理硬件故障。

## 准备

1. 相机正常时，用 [Linux 路线](../../README.md)完成原始备份并校验，保留两遍镜像和哈希。
2. 准备恢复清单：在 `linux/` 目录，用自己的两遍用户区镜像和核对后的分区布局生成 `offline-verification.json`，命令见下文。它包含分区名称、偏移、大小和 `read1_sha256`。
3. 安装 fastboot 路线的 Python 依赖和 Android platform-tools；`fastboot` 应在 PATH 中，也可用恢复工具的 `--fastboot /path/to/fastboot` 指定。
4. 使用随仓库发布的 `prebuilt/` 正式配套镜像；主机工具按完整 SHA-256 检查镜像，并在交接前校验正在运行的 stage1。

## 从 Linux 备份生成恢复清单

以下命令在 `linux/` 目录执行。示例布局来自已验证固件，使用前按本机的
`/proc/partitions`、`/sys/class/block` 核对偏移和容量，不要直接套用于其他固件或机型。

```sh
BACKUP=/path/to/backup
.venv/bin/python host/a7r3_verify.py manifest --manifest "$BACKUP/manifest.json"
.venv/bin/python host/a7r3_verify.py sums --sums "$BACKUP/SHA256SUMS"
.venv/bin/python host/a7r3_verify.py slices \
  --read1 "$BACKUP/nflasha.read1.bin" --read2 "$BACKUP/nflasha.read2.bin" \
  --layout examples/partitions.a7r3.sample.tsv --json "$BACKUP/offline-verification.json"
```

前两项校验应通过。分区切片报告会记录两遍数据的差异；对于有差异的可写分区，
应先判断哪一份内容适合恢复。恢复工具默认使用 `read1`，并校验对应的切片哈希。
`manifest.json` 与分区清单用途不同，不能相互替代。

## 先做离线准备

以下命令从 `fastboot/` 执行，命令使用本路线 `.venv/` 中的解释器。
`/path/to/backup` 替换为实际备份目录，分区名按故障与备份内容选择。

```sh
.venv/bin/python host/restore_rescue.py \
  --backup-dir /path/to/backup --partitions nflasha3,nflasha7 \
  --prepare-only --out-dir /tmp/a7r3-recovery-prep
```

此模式在电脑上切片、生成 sparse 并核对备份哈希，不连接相机。
工具使用随仓库提供的 `tools/make_sparse.py`。范围、长度或哈希错误会在接触相机前终止。

## 写入并回读

接好硬件并注入 stage1，再执行：

```sh
.venv/bin/python host/restore_rescue.py \
  --backup-dir /path/to/backup --partitions nflasha3,nflasha7
```

脚本加载可写 stage2，对指定分区执行 sparse 写入与回读校验。确认结果后再重启。
长会话已验证越过约 4 分钟复位点；大量分区可一次恢复。操作见 [fastboot README](../README.md)。
恢复工具只写入显式指定的用户分区，不自动重启。

## 造砖→救砖演练实测（A7R3 v3.10，2026-11-29）

分区角色与禁区依据本机 SDM2 分区表、Sony `ILCE-7RM3` GPL 内核源码（`root=/dev/nflasha7`、ext2 魔数 `0xEF53`）与实机行为逐一核对：
绝对禁区 = `nflashaB0/B1`、`nflasha3`、`nflasha4`、`nflasha7`、`nflasha15`（无备份时严禁写）。
本演练在**持有本机两遍一致备份**前提下受控进行，仅写用户分区，boot0/分区表始终不动。

### 目标筛选结论

| 分区 | 写零后冷启动 | 能否做持久砖 | 原因 |
| :--- | :--- | :--- | :--- |
| `nflasha5` (WBI) | 自愈 | **不能** | 头 `WBI1` 魔数+payload 校验，失效即回退完整初始化；冷启动不重建 WBI |
| `nflasha4` (标定) | 行为不定 | 不宜 | 逐机标定；且实测会被固件运行期重写（再生） |
| `nflasha7` (rootfs) | **失败** | **能（推荐）** | ext2 魔数 `0xEF53` 失效→mount root 失败，无回退源 |

`nflasha5` 三种写零形态（整分区零／头合法+payload 零／头零）冷启动均自愈，故排除。
`nflasha7` 写零后冷/暖启动均失败：仅 RTOS 取景工作（`nflasha3` 完好）、Linux 起不来→看门狗循环重启，
实证双核架构中 RTOS 不依赖 n7、Linux 依赖 n7。

### 演练协议与证据

1. 离线预切：`restore_rescue.py --partitions nflasha7 --prepare-only` → slice SHA `1dc5c90230f2603e…` PASS。
2. 写零：`make_sparse` 全零 8 MiB → `fastboot flash nflasha7` → 回读全零（SHA `2daeb1f36095b44b…`==零8M）。
3. 冷启动观察：仅取景+定时重启=持久砖成立。
4. 救砖：注入 stage1→`restore_rescue.py --partitions nflasha7`→回读 SHA `1dc5c90230f2603e…`==备份→`fastboot reboot`→完全正常开机。

附带实测：`nflasha4` 恢复后正常启动会被固件重写（回读≠备份），属运行期再生，保持 live 版本不回刷旧备份；
`nflasha5` 恢复后冷启动不重建（回读==备份）。

### 安全边界

救砖入口只依赖 boot0+分区表+Multi 串口/复位物理链路；只要这些完好，任何用户分区砖都可经注入+备份恢复。
不可救情形见 [README](../README.md)：boot0/boot1 坏、分区表坏、物理链路/电源 MCU/电池坏、
eMMC 物理坏、RPMB/OTP/eFuse、备份与 live 固件版本不匹配。
