#!/bin/bash
# Phoenix GFX power-up in the Linux driver's order: PSP ring, TOC and TMR, the firmware of every engine through
# LOAD_IP_FW, RLC autoload, then the SMU messages that switch GFX on (EnableGfxImu with 1). Firmware from $G/fw at
# the offsets and sizes of linux-firmware's gc_11_0_1/psp_13_0_4 files. Run as root (phxboot) or as a user with sudo.
# Require the existing hardware watchdog; never cancel unrelated shutdown requests.
set -euo pipefail
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo
G=${PHX_GPU_DIR:-/Users/Shared/gpu}
P(){ $SUDO /usr/bin/python3 -I "$G/phxctl/phx_checked.py" "$G/phxctl/phxctl" "$@"; }
# Resolve addresses before touching the GPU or arming a reboot. Requires the layout-aware mesboot.
layout=$($SUDO "$G/phxctl/mesboot" layout) || exit 1
layout_pattern='MC=(0x[0-9a-fA-F]+) physical=(0x[0-9a-fA-F]+) size=(0x[0-9a-fA-F]+)'
if [[ ! "$layout" =~ $layout_pattern ]]; then
    echo "cannot read GPU memory layout; refusing bring-up" >&2; exit 1
fi
mc_base=${BASH_REMATCH[1]}; fb_phys=${BASH_REMATCH[2]}
toc_mc=$((mc_base + 0x04000000))
tmr_mc=$((mc_base + 0x08000000)); tmr_phys=$((fb_phys + 0x08000000))
echo "== watchdog: existing hardware watchdog required =="
[[ $(/usr/sbin/sysctl -n debug.phx_wdt_state) == 1 ]] || { echo 'watchdog not feeding' >&2; exit 1; }
if /usr/sbin/ioreg -rc NMXAccel -d0 | grep -q NMXAccel; then
    echo 'GPU already active; refusing reinitialization' >&2; exit 1
fi
P psp destroy
P psp create 0x1100000
P stage "$G/fw/psp_13_0_4_toc.bin" 256 2304 0x0
P raw 0x20 $((toc_mc & 0xffffffff)) $((toc_mc >> 32)) 0x900 0 0 0
P raw 0x5 $((tmr_mc & 0xffffffff)) $((tmr_mc >> 32)) 0x4000000 0x2 $((tmr_phys & 0xffffffff)) $((tmr_phys >> 32))
echo "== load firmware =="
L(){ P loadfw "$@" 2>&1 | tee -a "$G/fwaddr.log"; }
: > "$G/fwaddr.log"
L "$G/fw/gc_11_0_1_pfp.bin" 256 263168 2 0x000000
L "$G/fw/gc_11_0_1_me.bin"  256 263168 1 0x100000
L "$G/fw/gc_11_0_1_mec.bin" 256 267008 4 0x200000
L "$G/fw/sdma_6_0_1.bin"    256 17408 71 0x380000
L "$G/fw/sdma_6_0_1.bin"    17664 16896 72 0x3C0000
L "$G/fw/gc_11_0_1_mes_2.bin" 256 135648 33 0x400000
L "$G/fw/gc_11_0_1_mes_2.bin" 135904 131072 34 0x440000
L "$G/fw/gc_11_0_1_mes1.bin" 256 104272 81 0x480000
L "$G/fw/gc_11_0_1_mes1.bin" 104528 131072 82 0x4C0000
L "$G/fw/gc_11_0_1_imu.bin" 256 66048 68 0x500000
L "$G/fw/gc_11_0_1_imu.bin" 66304 66048 69 0x600000
L "$G/fw/gc_11_0_1_rlc.bin" 25344 2560 20 0x700000
L "$G/fw/gc_11_0_1_rlc.bin" 27904 21104 21 0x720000
L "$G/fw/gc_11_0_1_rlc.bin" 49008 66048 26 0x800000
L "$G/fw/gc_11_0_1_rlc.bin" 115056 33280 48 0x840000
L "$G/fw/gc_11_0_1_rlc.bin" 148336 8704 25 0x880000
L "$G/fw/gc_11_0_1_rlc.bin" 256 25088  8 0x300000
echo "== AUTOLOAD_RLC =="
P autoload
echo "== SMU 0x3, 0x2, EnableGfxImu(param=1) (linux order) =="
P smu 0x3 0 | tail -1
P smu 0x2 0 | tail -1
P smu 0x16 1 | tail -1
sleep 2
P regs 0xee7e 0x21a0 0x2004 0x263e
echo "firmware bring-up complete"
