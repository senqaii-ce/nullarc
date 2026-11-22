#!/bin/bash
# Once per boot (LaunchDaemon local.phxboot): GPU bring-up and the Metal accelerator claim; when PhxAMDFB took the panel
# (M2) also the display arming, before WindowServer opens the panel. PhxAMDFB holds the GPU busy from boot until this
# script releases it (or its 120 s timer does), so GPUWrangler publishes the GPU with its accelerator and WindowServer
# composites on the 780M from its first start. Fail-safes: a boot whose previous attempt never finished skips everything,
# turns itself off and leaves PhxAMDFB off (the marker survives a hang); WindowServer crashing 3 times in 90 s is taken
# off the GPU; NVRAM phxfb-boot is armed again only after a good M2 boot and only while $G/phxboot-m2 exists.
# Kill switch: the file $G/phxboot-off. A phxboot-desktop-once request overrides it
# for one attempt only, retains OFF, allows only WindowServer/probes and never rearms NVRAM. That boot also ends by
# itself after ONCE_LIMIT seconds, whether or not a test runner ever starts.
G=${PHX_GPU_DIR:-/Users/Shared/gpu}
LOG=/var/log/phxboot.log; MARK=/var/db/phxboot.pending; OFF=$G/phxboot-off
ONCE=$G/phxboot-desktop-once; DESKTOP_ONCE=0
ALLOW=/Library/GPUBundles/nvmtl-allow.txt; DR=/Library/Logs/DiagnosticReports
exec >>"$LOG" 2>&1
echo "== $(date '+%F %T') phxboot"
release() { sysctl -w debug.phxfb_hold=0 >/dev/null 2>&1; }
# NVRAM changes reach flash on a clean shutdown only, unless forced: the arming written after a good boot was lost when
# the battery ran out overnight, and the next boot left WindowServer on the firmware framebuffer (2026-10-22)
nv_commit() { nvram IONVRAM-FORCESYNCNOW-PROPERTY=phxfb >/dev/null 2>&1; }
apps_only() { printf '# phxboot: Metal for the built-in test tools only\n-WindowServer\n' > "$ALLOW"; }
desktop_only() { printf '# phxboot: one-boot compositor test; built-in probes also allowed\n!WindowServer\n' > "$ALLOW"; }
# every process gets the Metal device; WindowServer too once the accelerator is armed (NullMoth's own default list).
# Denied ("-name", before "*"): the background neural-network users. mediaanalysisd (Photos analysis, which starts by
# itself on an idle Mac on power) ran Espresso convolution kernels and hung the GPU within seconds (2026-10-21), and
# Spotlight and photoanalysisd load the same MPS/Espresso kernels; on the CPU they only take longer.
# iconservicesagent was denied once too, for flat yellow/green icons; that was the plugin's storage-texture aliasing
# (fixed 2026-10-21).
DENY="mediaanalysisd photoanalysisd Spotlight"
all_apps() { { printf '# phxboot: Metal for every app%s\n' "$1"; for d in $DENY; do printf -- '-%s\n' "$d"; done
               printf '*\n'; [ -z "$2" ] || printf '%s\n' "$2"; } > $ALLOW; }
# PhxAMDFB without the arming leaves the panel black: give up on M2 (until $G/phxboot-m2 is put back) and reboot into
# the firmware framebuffer
m2_fail() {
    echo "M2 failed ($1): PhxAMDFB off, rebooting"
    touch "$OFF"; apps_only; sysctl -w debug.phxagdc=0 >/dev/null 2>&1
    nvram -d phxfb-boot; nv_commit; rm -f "$MARK" $G/phxboot-m2; sync; shutdown -r now; exit 0
}
# PhxAMDFB comes from the Aux KC, which loads well after PhxBringup: wait for the panel's framebuffer (PhxAMDFB, or
# IONDRV when PhxAMDFB was not armed) before telling which one took it
ONCE_LIMIT=2400; READY_LIMIT=480; TIMER=0
READY=/Users/Shared/rx16-desktop-ready      # the test runner makes it when the owner is ready; removed at each one-shot
# In a session of its own: launchd ends this job's process group when the script exits, the timer must survive that.
# It reports success only once it is in that session. It counts seconds instead of reading the clock, which is often set
# during the boot, and ends the boot at READY_LIMIT without a READY file, else at ONCE_LIMIT.
once_timer() {
    perl -e 'use POSIX qw(setsid); my ($n, $wait, $file) = @ARGV; pipe(my $r, my $w) or exit 1;
             defined(my $p = fork) or exit 1;
             if ($p) { close $w; $SIG{ALRM} = sub { exit 1 }; alarm 5; exit((<$r> // "") eq "ready\n" ? 0 : 1) }
             close $r; my $s = setsid(); (defined $s && $s > 0) or exit 1;
             $| = 1; print $w "ready\n"; close $w or exit 1;
             for my $i (1..$n) { sleep 1; last if $i >= $wait && !-e $file }
             print "one-boot time limit reached: rebooting\n"; system("sync &");
             for (1..10) { exit 0 if system("shutdown", "-r", "now") == 0; sleep 10 }' \
        "$ONCE_LIMIT" "$READY_LIMIT" "$READY" </dev/null
}
wait_fb() { for i in $(seq 1 90); do ioreg -rc IOFramebuffer -d0 | grep -q 'class ' && break; sleep 1; done; }
if [ -e "$ONCE" ]; then
    # Consume before any GPU operation. OFF remains present even after success,
    # and PhxAMDFB itself consumes its NVRAM arming: the following boot is off.
    DESKTOP_ONCE=1
    touch "$OFF" || exit 1
    rm "$ONCE" || exit 1
    sync
    echo "one-boot desktop test: startup stays disabled for subsequent boots"
    rm -f "$READY" && [ ! -e "$READY" ] && once_timer &&
        { TIMER=1; echo "one-boot time limit armed: reboot in $ONCE_LIMIT s, in $READY_LIMIT s if nobody is ready"; }
elif [ -e "$OFF" ]; then
    echo "kill switch present: built-in probes only, no GPU initialization"
    apps_only || exit 1
    release; exit 0
fi
if [ -e "$MARK" ]; then
    echo "previous attempt did not finish: phxboot and PhxAMDFB off"
    touch "$OFF"; apps_only; rm -f "$MARK"; nvram -d phxfb-boot; nv_commit; sync
    wait_fb; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && { echo "PhxAMDFB took the panel: rebooting"; shutdown -r now; }
    release; exit 0
fi
for i in $(seq 1 60); do ioreg -l | grep -q '"phx-build"' && break; sleep 1; done
wait_fb
M2=0; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && M2=1
ioreg -l | grep -q '"phx-build"' || {
    [ $M2 = 1 ] && m2_fail "PhxBringup not loaded"
    if [ "$DESKTOP_ONCE" = 1 ]; then nvram -d phxfb-boot; nv_commit; sync; fi
    echo "PhxBringup not loaded"; exit 1
}
echo "PhxAMDFB on the panel: $M2"
if [ "$DESKTOP_ONCE" = 1 ] && [ "$M2" != 1 ]; then
    echo "one-boot desktop test requires PhxAMDFB; startup remains disabled"
    apps_only; nvram -d phxfb-boot; nv_commit; sync; release; exit 1
fi
bringup_fail() {
    echo "bring-up failed: $1; startup disabled until inspection"
    touch "$OFF"; apps_only; sync
    [ "$M2" = 1 ] && m2_fail "$1"
    release; exit 1
}
[ "$DESKTOP_ONCE" = 0 ] || [ "$TIMER" = 1 ] || bringup_fail "one-boot time limit not armed"
touch "$MARK" || bringup_fail "cannot persist attempt marker"
sync
apps_only || bringup_fail "cannot restrict Metal allow list"
if [ "$DESKTOP_ONCE" = 1 ]; then
    ioreg -l | grep -Eq '"phx-build" = 63$' || bringup_fail "one-boot test requires b63"
    # A macOS update can remove the targets of the two GPUBundles links.
    for file in NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver nvmtl/libvulkan.dylib \
                nvmtl/libvulkan_radeon.dylib nvmtl/radeon_icd.json; do
        path="${ALLOW%/*}/$file"
        [ -f "$path" ] && [ -r "$path" ] && [ -s "$path" ] || bringup_fail "missing display runtime: $file"
    done
    # Opens a read-only user client so the lazy safety counters exist. No GPU initialization.
    "$G/phxctl/mesboot" layout || bringup_fail "layout/counter registration"
    # The recorder establishes the existing C6/watchdog policy independently at boot.
    # Leave time inside PhxAMDFB's 120-second panel hold; do not race that worker.
    ready=0
    for i in $(seq 1 20); do
        if [ "$(sysctl -n debug.phx_cc6 2>/dev/null)" = 0 ] &&
           [ "$(sysctl -n debug.phx_wdt_state 2>/dev/null)" = 1 ] &&
           [ "$(sysctl -n debug.phx_ktext_on 2>/dev/null)" = 1 ]; then ready=1; break; fi
        sleep 1
    done
    [ "$ready" = 1 ] || bringup_fail "boot guards not ready"
    for key in phx_dma_unsafe phx_tlb_timeouts phx_mem_quarantined phx_mem_quarantine_total phx_mem_reclaimed phx_vm_faults phx_ktext_hits; do
        [ "$(sysctl -n debug.$key 2>/dev/null)" = 0 ] || bringup_fail "unsafe or unavailable $key"
    done
fi
MC=1 CS=1 ADOPT=1 GFX=1 AG=1 bash "$G/full.sh" kiqsched || bringup_fail "firmware/queue initialization"
"$G/phxctl/mesboot" claim || bringup_fail "accelerator claim"
# no BO cache flushing per submit/wait (the GPU maps system memory snooped): 41 fps window drag instead of 13, and no
# artifacts seen (2026-10-20)
sysctl -w debug.phxbos_flush=0 >/dev/null 2>&1
for i in $(seq 1 20); do ioreg -rc NMXAccel -d0 | grep -q NMXAccel && break; sleep 1; done
if ! ioreg -rc NMXAccel -d0 | grep -q NMXAccel; then
    bringup_fail "NMXAccel did not start"
fi
if [ $M2 = 1 ]; then
    # The display pipe copies frames into the scan-out through the carve-out's system-RAM view (debug.phxfb_alias=1,
    # PhxFB's default). On the RX16 that path stopped the whole machine within minutes (2026-11-15: b61 desktop after
    # ~5900 copies, E3 after ~8000), while through the BAR 74000 copies passed (E4). $G/phxfb-alias-off selects the
    # BAR before the pipe first asks for its scan-out; without it nothing changes.
    if [ -e "$G/phxfb-alias-off" ]; then
        sysctl -w debug.phxfb_alias=0 >/dev/null || m2_fail "scan-out copy path"
        echo "scan-out copy path: BAR (phxfb-alias-off)"
    fi
    sysctl -w debug.nvaccelfb=1 >/dev/null || m2_fail "accelerator arming"; sleep 1
    sysctl -w debug.nvaccel_iop=1 >/dev/null || m2_fail "display pipe enable"
    sysctl -w debug.nvaccelfb=3 >/dev/null || m2_fail "display pipe registration"; sleep 1
    sysctl -w debug.phxagdc=1 >/dev/null || m2_fail "AGDC enable"; sleep 1
    # frames copied with SSE streaming loads (XMM saved around them): 1.0 ms a frame against 2.1 (2026-10-20)
    if [ "$DESKTOP_ONCE" = 1 ]; then
        sysctl -w debug.nvaccel_iop_sse=0 >/dev/null || m2_fail "basic copy mode"
    else
        sysctl -w debug.nvaccel_iop_sse=1 >/dev/null || m2_fail "SSE copy mode"
    fi
    # a copied frame completes on the next VBL tick, as a flip latches: fewer frames presented twice within one refresh
    # and then a skipped one (2026-10-21)
    sysctl -w debug.nvaccel_iop_vsync=1 >/dev/null 2>&1
    # One-boot experiments (RX16 freeze hunt): $G/phxboot-experiment holds name=value lines for a fixed set of display
    # and PM settings, applied here as root before WindowServer opens the panel (a reboot drops the user's sudo, so
    # setting them after login failed). Anything else in the file, or a failed setting, stops the test.
    if [ "$DESKTOP_ONCE" = 1 ] && [ -f "$G/phxboot-experiment" ]; then
        while IFS='=' read -r name value || [ -n "$name" ]; do
            case "$name" in ''|'#'*) continue ;; esac
            case "$name" in
                nvaccel_iop_async|nvaccel_surface_gpu_on|nvaccel_iop_vsync|nvaccel_iop_sse|phxagdc|phxfb_alias|phx_pm_ms|\
                phx_pm_mode|phx_pm_gfx_max) ;;
                *) m2_fail "experiment setting $name is not allowed" ;;
            esac
            [[ "$value" =~ ^[0-9]+$ ]] || m2_fail "experiment value for $name is not a number"
            sysctl -w "debug.$name=$value" >/dev/null || m2_fail "experiment setting $name=$value"
            echo "experiment: debug.$name=$value"
        done < "$G/phxboot-experiment"
    fi
    if [ "$DESKTOP_ONCE" = 1 ]; then desktop_only || m2_fail "cannot set compositor allow list"
    else all_apps "; WindowServer composites on the 780M (armed only)" '!WindowServer'; fi
    # WindowServer's process starts early but opens the panel only once GPUWrangler publishes the GPU, which the busy
    # hold delays. A panel opened before the arming (the hold timed out) stays black, and a restarted WindowServer then
    # asserts in CoreDisplay_CreateDisplayForCGXDisplayDevice and hangs: no way back but a reboot.
    ioreg -rc PhxAMDFB -d2 | grep -q IOFramebufferUserClient && m2_fail "WindowServer opened the panel before the arming"
    # crash reports and watchdog spins (WindowServer_..._userspace_watchdog_timeout.spin) both count
    before=$(ls $DR | grep -c '^WindowServer[-_]')
    release
    echo "armed and released at $(date '+%T'); agdc $(sysctl -n debug.phxagdc)"
    for ((t = 0; t < 90; t += 5)); do
        sleep 5
        n=$(( $(ls $DR | grep -c '^WindowServer[-_]') - before ))
        [ "$DESKTOP_ONCE" = 1 ] && [ "$n" -gt 0 ] && m2_fail "WindowServer report during one-boot test"
        [ $n -ge 3 ] && m2_fail "WindowServer crashed or hung $n times on the 780M"
    done
    pgrep -qx WindowServer || m2_fail "no WindowServer"
    echo "WindowServer pid $(pgrep -x WindowServer), frames on the panel $(sysctl -n debug.nvaccel_iop_ok)"
else
    release
    all_apps " (WindowServer stays on the firmware framebuffer)" ""
fi
if [ "$DESKTOP_ONCE" = 0 ] && [ -e "$G/phxboot-m2" ]; then
    nvram phxfb-boot=1 && { nv_commit; echo "PhxAMDFB armed for the next boot"; }
fi
rm -f "$MARK"; sync
echo "done $(date '+%T')"

# A GPU hang leaves WindowServer waiting on a fence until watchdogd kills it, and every WindowServer after it hangs the
# same way: the session is logged out and the screen stays black. There is no GPU reset yet, so two WindowServer
# reports within 5 minutes reboot the Mac; three such reboots within an hour take WindowServer off the GPU.
watch_hangs() {
    local base n now first=0
    if [ "$DESKTOP_ONCE" = 1 ]; then base=$before
    else base=$(ls $DR | grep -c '^WindowServer-.*\.ips$'); fi
    while sleep 15; do
        if [ "$DESKTOP_ONCE" = 1 ]; then n=$(ls $DR | grep -c '^WindowServer[-_]')
        else n=$(ls $DR | grep -c '^WindowServer-.*\.ips$'); fi
        [ $n -gt $base ] || continue
        [ "$DESKTOP_ONCE" = 1 ] && m2_fail "WindowServer report after one-boot test startup"
        now=$(date +%s); [ $first = 0 ] && first=$now
        if [ $((n - base)) -ge 2 ]; then
            echo "$(date '+%F %T') WindowServer hung $((n - base)) times on the GPU: rebooting"
            echo $now >> $G/hang-reboots
            if [ $(awk -v t=$((now - 3600)) '$1 > t' $G/hang-reboots | wc -l) -ge 3 ]; then
                echo "3 GPU hangs within an hour: WindowServer goes back to the firmware framebuffer"
                rm -f $G/phxboot-m2; nvram -d phxfb-boot; nv_commit
            fi
            sync; ${PHX_REBOOT:-shutdown -r now}; return
        fi
        [ $((now - first)) -gt 300 ] && { base=$n; first=0; }
    done
}
[ $M2 = 1 ] && watch_hangs
