# Sony A7R3 / ILCE-7RM3 (CXD90045, ARMv7-A) fastboot stage 1 payload.

CROSS_COMPILE ?= arm-none-eabi-
CC      := $(CROSS_COMPILE)gcc
LD      := $(CROSS_COMPILE)ld
OBJCOPY := $(CROSS_COMPILE)objcopy
OBJDUMP := $(CROSS_COMPILE)objdump
SIZE    := $(CROSS_COMPILE)size
PYTHON  ?= python

TARGET   := fastboot
BUILD    ?= build
LDSCRIPT ?= link.ld

CFLAGS  := -march=armv7-a -mthumb -mfloat-abi=soft \
           -mno-unaligned-access -ffreestanding -fno-builtin \
           -fno-stack-protector -fno-pic -fno-common \
           -fno-asynchronous-unwind-tables -fno-unwind-tables \
           -fno-tree-loop-distribute-patterns \
           -ffunction-sections -fdata-sections \
           -Os -g -std=gnu11 -Wall -Wextra -Wno-unused-parameter -Iinclude

LDFLAGS := -T $(LDSCRIPT) -nostdlib --gc-sections -Map=$(BUILD)/$(TARGET).map \
           --build-id=none
LIBGCC  := $(shell $(CC) $(CFLAGS) -print-libgcc-file-name)

# Link order is part of the stage1 ABI; keep usb_phy before usb.
SRCS_C := src/delay.c src/dwc3.c src/fastboot_min.c \
          src/led.c src/log.c src/main.c src/reset.c src/usb_phy.c src/usb.c
SRCS_S := $(wildcard src/*.S)
OBJS   := $(patsubst src/%.S,$(BUILD)/%.o,$(SRCS_S)) \
          $(patsubst src/%.c,$(BUILD)/%.o,$(SRCS_C))

.PHONY: all clean disasm size

all: $(BUILD)/$(TARGET).bin

$(BUILD)/$(TARGET).bin: $(BUILD)/$(TARGET).elf
	$(OBJCOPY) -O binary $< $@
	@$(PYTHON) -c "import pathlib,sys; p=pathlib.Path(sys.argv[1]); print(f'=== {p}: {p.stat().st_size} bytes ===')" $@

$(BUILD)/$(TARGET).elf: $(OBJS) $(LDSCRIPT)
	$(LD) $(LDFLAGS) -o $@ $(OBJS) "$(LIBGCC)"

$(BUILD)/%.o: src/%.c $(wildcard include/*.h) | $(BUILD)
	$(CC) $(CFLAGS) -c -o $@ $<

$(BUILD)/%.o: src/%.S | $(BUILD)
	$(CC) $(CFLAGS) -c -o $@ $<

$(BUILD):
	$(PYTHON) -c "import pathlib,sys; pathlib.Path(sys.argv[1]).mkdir(parents=True, exist_ok=True)" $(BUILD)

size: $(BUILD)/$(TARGET).elf
	$(SIZE) -A $<

disasm: $(BUILD)/$(TARGET).elf
	$(OBJDUMP) -d $< > $(BUILD)/$(TARGET).disasm.txt
	@echo $(BUILD)/$(TARGET).disasm.txt

clean:
	$(PYTHON) -c "import pathlib,shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" $(BUILD)
