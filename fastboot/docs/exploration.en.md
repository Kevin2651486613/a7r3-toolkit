# Memory and eMMC partition reads

[Bare-metal guide](../README.en.md) · [Linux route](../../README.en.md) · [简体中文](exploration.md)

Stage1 exposes USB memory access; stage2 provides eMMC and fastboot operations.

## Read memory

After injecting stage1 (on the A7R3 Multi route the camera USB-C stays on the
host), before loading stage2:

```sh
fastboot oem peek:fe020000:100
```

Addresses and lengths are hexadecimal; this reads the first 256 bytes of stage1.
Reads are limited to 4 KiB with four-byte alignment. Allowed ranges are
`0xf0000000–0xf3ffffff` and `0xfe000000–0xfeffffff`. Choose addresses using the
hardware memory map; peripheral-register reads can have side effects.

`oem call` and `oem load` support program loading and execution.
`host/bootstrap.py` handles the complete stage2 handoff, including
fingerprinting the running stage1.

## Read eMMC

Load stage2 and list partitions with `fastboot oem partition`. Standard
`fastboot fetch` is **not** supported by stage2; partition readback goes through
the OEM `fetch:` command inside `host/backup_compare.py` / `host/restore_rescue.py`.
To compare with your backup:

```sh
.venv/bin/python host/backup_compare.py \
  --backup-dir /path/to/backup --partitions nflasha3,nflasha7
```

The backup needs `offline-verification.json`; see [recovery](recovery.en.md) to
create it. Long sessions have been validated past the four-minute reset point;
large partitions can be read in one session. See the
[long-session workflow](long-session.en.md).

## Read BootROM

The published bare-metal peek allow-list excludes ROM addresses, and stage2
has no ROM-copy command. Use the [Linux BootROM reader](../../linux/helpers/bootrom-reader/README.en.md)
for extraction. Historical bare-metal extraction evidence remains in the research
project and is not presented as a ready-to-run command in this repository.
