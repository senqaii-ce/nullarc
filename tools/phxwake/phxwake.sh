#!/bin/bash
# After a system wake or a canceled sleep: if PhxBringup froze the GPU queues for the sleep and the GPU came back in
# its power-on state (GRBM_STATUS reads 0 after a hibernation), bring it up again, then let WindowServer back in.
# Called by phxwaked (LaunchDaemon local.phxwake); log /var/log/phxwake.log.
#   Exit 0: nothing was held, or the GPU is back. Anything else means the GPU is held or its state is unknown, and
#   phxwaked then prepares a startup-OFF normal restart (B-43). The driver's own state (debug.phx_gpu_state, b61) decides,
#   not a register read alone: GRBM_STATUS cannot tell "never brought up", "frozen for a sleep" and "frozen but never
#   powered off" apart (B-45). Queues frozen on a GPU that kept its power are not resumed here: that is a failure.
#   kext side: PhxBringup holds submissions from the sleep until the queues are adopted again and drops stale VMID
#   bindings; PhxAMDFB debug.phxfb_wake=1 opens IOFramebuffer's paging gate; debug.nvaccelfb=9 closes the display
#   machine's pending mode change and enables the accelerator.
export HOME=/Users/Shared; G=/Users/Shared/gpu; P=$G/phxctl/phxctl
exec >>/var/log/phxwake.log 2>&1
echo "== $(date '+%F %T') wake"
# debug.phx_gpu_state bits
ST_COMPUTE=1; ST_GFX=2; ST_SLEEPING=4; ST_SUSPENDED=8; ST_DMA_UNSAFE=16; ST_VALID=64
ST_QUEUES=$((ST_COMPUTE | ST_GFX))
# The driver's state, or failure: a missing sysctl (older kext), a non-number or a value without the valid bit.
gpu_state() {
    local s
    s=$(sysctl -n debug.phx_gpu_state 2>/dev/null) || return 1
    [[ "$s" =~ ^[0-9]+$ ]] || return 1
    (( s & ST_VALID )) || return 1
    echo "$s"
}
# GRBM_STATUS as 0x........, or failure. phxctl prints "0x02004: (error) 0x00000000" and still exits 0 when the read
# fails, and prints nothing when it cannot open the driver: both must not look like a running GPU.
grbm_status() {
    local out
    out=$($P regs 0x2004 2>&1) || return 1
    [[ "$out" =~ ^0x02004:\ (0x[0-9a-fA-F]{8})$ ]] || return 1
    echo "${BASH_REMATCH[1]}"
}
if [ -e $G/phxboot-off ]; then
    # Startup OFF: the desktop is not on the GPU. A headless test bring-up may still have been frozen; say so, but
    # a restart would cost the session for test programs only.
    if s=$(gpu_state) && (( s & (ST_SUSPENDED | ST_SLEEPING) )); then
        echo "GPU off (kill switch); driver state $s: test GPU stays held until a restart, desktop not affected"
    else
        echo "GPU off (kill switch): nothing to do"
    fi
    exit 0
fi
ioreg -rc NMXAccel -d0 | grep -q NMXAccel || { echo "no accelerator: nothing to do"; exit 0; }
s=$(gpu_state) || { echo "cannot read the driver's GPU state (debug.phx_gpu_state): failure"; exit 3; }
# The driver's wake callback clears the sleeping bit before this runs; allow a late one 5 s, never assume it.
for _ in $(seq 1 50); do
    (( s & ST_SLEEPING )) || break
    sleep 0.1
    s=$(gpu_state) || { echo "cannot read the driver's GPU state (debug.phx_gpu_state): failure"; exit 3; }
done
if (( s & ST_SLEEPING )); then echo "driver still in its sleep drain 5 s after the wake (state $s): failure"; exit 4; fi
if (( s & ST_DMA_UNSAFE )); then echo "DMA safety lost (state $s): the GPU cannot resume before a restart"; exit 6; fi
if ! (( s & ST_SUSPENDED )); then
    if (( (s & ST_QUEUES) == ST_QUEUES )); then echo "queues were not held (state $s): nothing to do"; exit 0; fi
    echo "accelerator present but the queues are neither adopted nor held (state $s): failure"
    exit 5
fi
if ! v=$(grbm_status); then echo "GRBM_STATUS read failed (driver state $s): failure"; exit 7; fi
if [ "$v" != "0x00000000" ]; then
    echo "queues held but the GPU kept its state (GRBM_STATUS $v, driver state $s): retained-state resume is not supported"
    exit 8
fi
t0=$(date +%s)
# Keep the complete bring-up log and its exit status. A failed adoption must not
# open the display gates, including when quarantine intentionally refuses it.
MC=1 CS=1 ADOPT=1 GFX=1 AG=1 bash "$G/full.sh" kiqsched
wake_bringup_status=$?
if [ "$wake_bringup_status" -ne 0 ]; then
    echo "GPU bring-up failed (status $wake_bringup_status): leaving wake gates closed"
    exit "$wake_bringup_status"
fi
# Success is the driver's word, not the bring-up's exit status alone: both queues adopted, nothing held.
s=$(gpu_state) || { echo "cannot read the driver's GPU state after the bring-up: leaving wake gates closed"; exit 3; }
if (( s & (ST_SUSPENDED | ST_SLEEPING | ST_DMA_UNSAFE) )) || (( (s & ST_QUEUES) != ST_QUEUES )); then
    echo "bring-up returned but the driver state is $s: leaving wake gates closed"
    exit 9
fi
sysctl -w debug.phxbos_flush=0 >/dev/null 2>&1
if ! sysctl -w debug.phxfb_wake=1 >/dev/null; then
    echo "framebuffer wake gate failed: accelerator remains disabled"
    exit 1
fi
if ! sysctl -w debug.nvaccelfb=9 >/dev/null; then
    echo "accelerator wake failed"
    exit 1
fi
# what the boot does after the bring-up (gpuclk.sh): clock cap and clock gating
$P smu 0x1b 800 | tail -1
if [ -x /usr/local/libexec/gpucg.sh ] && [ ! -e $G/gpucg-off ]; then /usr/local/libexec/gpucg.sh all; fi
echo "done in $(( $(date +%s) - t0 )) s: GRBM_STATUS $(grbm_status || echo unreadable), driver state $s, frames $(sysctl -n debug.nvaccel_iop_ok)"
