#!/bin/bash
# full.sh <mesboot step>: power the GPU up (bringup5.sh), open the doorbells, unhalt the CP and start MES with the GART,
# then run one mesboot step with its options from the environment (phxboot: MC=1 CS=1 ADOPT=1 GFX=1 AG=1 ... kiqsched).
# Preserve every failure and its output. Requires the existing hardware watchdog.
set -eo pipefail
G=${PHX_GPU_DIR:-/Users/Shared/gpu}
[[ $# == 1 ]] || { echo "usage: full.sh <mesboot step>" >&2; exit 2; }
SUDO=""; [ "$(id -u)" = 0 ] || SUDO=sudo
bash "$G/bringup5.sh"
$SUDO /usr/bin/python3 -I "$G/phxctl/phx_checked.py" "$G/phxctl/phxctl" wreg 0xDE0 1
$SUDO /usr/bin/python3 -I "$G/phxctl/phx_checked.py" "$G/phxctl/phxctl" wreg 0xA802 0
$SUDO /usr/bin/python3 -I "$G/phxctl/phx_checked.py" "$G/phxctl/phxctl" wreg 0xA803 0x01000000
$SUDO "$G/phxctl/mesboot" gart
$SUDO "$G/phxctl/mesboot" mes
$SUDO env MESBOOT_MC="${MC:-}" MESBOOT_CS="${CS:-}" MESBOOT_VMT="${VMT:-}" PTE_SYS="${PS:-}" PTE_NOFB="${NF:-}" FAULT_DEFAULT="${FD:-}" PT_SYS="${PTS:-}" VARONLY="${VAR:-}" PTE_EXTRA="${PX:-}" ROOT_FL="${RF:-}" AGPTEST="${AGP:-}" CTX0_OFF="${C0:-}" VM8="${V8:-}" VM8_MT="${VMT8:-}" IB0="${IB0:-}" VM8_FLAT="${FLAT:-}" VM8_SYS="${VSYS:-}" ADOPT="${ADOPT:-}" MESBOOT_GFX="${GFX:-}" ADOPT_GFX="${AG:-}" VM8_IBSYS="${IBSYS:-}" VM8_HI="${VHI:-}" "$G/phxctl/mesboot" "$1"
