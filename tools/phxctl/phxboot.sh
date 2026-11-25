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
# Everyday desktop (orch-72/73): while $G/phxboot-daily exists, a $G/phxboot-daily-next made by the guard (phxguard.py)
# at a healthy ordinary shutdown overrides the kill switch for one boot the same way, with the E26 profile
# ($G/phxboot-daily-profile) and no time limit. phxboot starts the guard before any GPU work and never re-arms; only the
# guard arms the next boot. A failure in such a boot leaves $G/phxboot-daily-block: no automatic re-arm.
G=${PHX_GPU_DIR:-/Users/Shared/gpu}
LOG=/var/log/phxboot.log; MARK=/var/db/phxboot.pending; OFF=$G/phxboot-off
ONCE=$G/phxboot-desktop-once; DESKTOP_ONCE=0
DAILY_ON=$G/phxboot-daily; DAILY_NEXT=$G/phxboot-daily-next; DAILY_BLOCK=$G/phxboot-daily-block; DAILY=0; STRICT=0
PROFILE=$G/phxboot-daily-profile; GUARD_LABEL=system/local.phxguard
GUARD_MODE=/var/run/phxguard.mode; GUARD_READY=/var/run/phxguard.ready; GUARD_ARMED=/var/db/phxguard.armed
GUARD_JOURNAL=/var/db/phxguard.json
ALLOW=/Library/GPUBundles/nvmtl-allow.txt; DR=/Library/Logs/DiagnosticReports
exec >>"$LOG" 2>&1
echo "== $(date '+%F %T') phxboot"
echo "boot $(sysctl -n kern.bootsessionuuid 2>/dev/null)"    # the guard finds this boot's section by it
release() { sysctl -w debug.phxfb_hold=0 >/dev/null 2>&1; }
# NVRAM changes reach flash on a clean shutdown only, unless forced: the arming written after a good boot was lost when
# the battery ran out overnight, and the next boot left WindowServer on the firmware framebuffer (2026-10-22)
nv_commit() { nvram IONVRAM-FORCESYNCNOW-PROPERTY=phxfb >/dev/null 2>&1; }
# NVRAM phxfb-boot verifiably gone: the forced sync worked and nvram says plainly that the variable is not found
# (the read must fail AND say so); an unverified clear blocks the everyday re-arm while daily mode is on
# The failure is also tied to this boot ($G/phxboot-nvfail holds its id): the guard and watch-now refuse that boot.
nv_unverified() {
    echo "NVRAM $1"
    sysctl -n kern.bootsessionuuid > "$G/phxboot-nvfail" 2>/dev/null
    [ -e "$DAILY_ON" ] && { echo "$(date '+%F %T') phxboot: NVRAM $1" >> "$DAILY_BLOCK"; }
    sync; return 1
}
nv_clear() {
    local out
    nvram -d phxfb-boot >/dev/null 2>&1
    nv_commit || { nv_unverified "forced sync failed"; return 1; }
    if out=$(nvram phxfb-boot 2>&1); then nv_unverified "phxfb-boot still answers"; return 1; fi
    [[ "$out" == *'data was not found'* ]] || { nv_unverified "read unclear: ${out:0:80}"; return 1; }
}
# Leave a panel PhxAMDFB took without an arming: clear NVRAM and reboot into the firmware framebuffer. When the clear
# cannot be verified, only one such reboot in a row (a marker that only a verified clear removes): no reboot loop.
panel_reboot() {
    if nv_clear; then rm -f "$G/phxboot-unverified-reboot"
    elif [ -e "$G/phxboot-unverified-reboot" ]; then
        echo "$1: NVRAM clear not verified again: NOT rebooting (no reboot loop)"; return 1
    elif ! touch "$G/phxboot-unverified-reboot" || [ ! -e "$G/phxboot-unverified-reboot" ]; then
        echo "$1: NVRAM clear not verified and the loop marker cannot be written: NOT rebooting"; return 1
    fi
    echo "$1: rebooting"; sync; shutdown -r now
}
apps_only() { printf '# phxboot: Metal for the built-in test tools only\n-WindowServer\n' > "$ALLOW"; }
desktop_only() { printf '# phxboot: one-boot compositor test; built-in probes also allowed\n!WindowServer\n' > "$ALLOW"; }
# the everyday accelerated desktop: WindowServer and Terminal (orch-96: CoreAnimation's software path made Terminal's
# letters reach the panel 3-5 s late under a TUI's output, p95 4820 ms; with Metal 51 ms), both only while armed
daily_list() { printf '# phxboot: everyday accelerated desktop\n!WindowServer\n!Terminal\n' > "$ALLOW"; }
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
daily_block() { [ "$DAILY" = 1 ] && { echo "$(date '+%F %T') $1" >> "$DAILY_BLOCK"; sync; }; return 0; }
m2_fail() {
    echo "M2 failed ($1): PhxAMDFB off, rebooting"
    daily_block "phxboot: $1"
    touch "$OFF"; apps_only; sysctl -w debug.phxagdc=0 >/dev/null 2>&1
    rm -f "$MARK" $G/phxboot-m2; panel_reboot "M2 failed"; exit 0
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
# The guard reports ready for this boot (its kernel log stream running, and on an accelerated boot the safety counters
# read) before the GPU is touched; without that no acceleration.
start_guard() {
    local boot; boot=$(sysctl -n kern.bootsessionuuid 2>/dev/null)
    [ ${#boot} = 36 ] || return 1
    rm -f "$GUARD_READY"; printf '%s %s\n' "$boot" "$1" > "$GUARD_MODE" || return 1
    launchctl kickstart "$GUARD_LABEL" >/dev/null 2>&1 || return 1
    for i in $(seq 1 30); do
        grep -qx "$boot $1 ready" "$GUARD_READY" 2>/dev/null && { echo "guard ready ($1)"; return 0; }
        sleep 1
    done
    return 1
}
# daily mode runs only over the kill switch: without it the old everyday path (Metal for all apps, NVRAM re-armed by
# phxboot) would start; put it back and take the GPU-off path below (orch-75)
if [ -e "$DAILY_ON" ] && [ ! -e "$OFF" ]; then
    echo "daily mode without the kill switch: kill switch restored"
    touch "$OFF" || exit 1
fi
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
elif [ -e "$DAILY_NEXT" ]; then
    # Consume before any GPU operation, as the one-shot test does: OFF stays, and PhxAMDFB consumes its NVRAM arming.
    # Valid only as the guard made it: the same fresh token in both files, daily mode on, the profile there, no block.
    token=$(head -c 200 "$DAILY_NEXT" 2>/dev/null); armed=$(head -c 200 "$GUARD_ARMED" 2>/dev/null)
    # ... and the guard's journal ends with that arming confirmed: armed true, the same boot and token (orch-79)
    n=$(plutil -extract boots raw -o - "$GUARD_JOURNAL" 2>/dev/null); journal=""
    if [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -gt 0 ] &&
       [ "$(plutil -extract "boots.$((n - 1)).ended.armed" raw -o - "$GUARD_JOURNAL" 2>/dev/null)" = true ]; then
        journal="$(plutil -extract "boots.$((n - 1)).boot" raw -o - "$GUARD_JOURNAL" 2>/dev/null) $(plutil -extract "boots.$((n - 1)).ended.prepared" raw -o - "$GUARD_JOURNAL" 2>/dev/null)"
    fi
    rm -f "$DAILY_NEXT" "$GUARD_ARMED"; [ ! -e "$DAILY_NEXT" ] || exit 1
    sync
    E26=$'nvaccel_iop_async=1\nnvaccel_iop_sse=1\nnvaccel_iop_vsync=1\nnvaccel_surface_gpu_on=1\nphx_pm_ms=250'
    profile=$(grep -v '^#' "$PROFILE" 2>/dev/null | grep -v '^[[:space:]]*$' | LC_ALL=C sort)
    if [ -e "$DAILY_ON" ] && [ "$profile" = "$E26" ] && [ ! -e "$DAILY_BLOCK" ] && [ ${#token} -gt 40 ] &&
       [ "$token" = "$armed" ] && [ "$token" = "$journal" ]; then
        DAILY=1; STRICT=1
        echo "everyday desktop: one accelerated boot (the guard arms the next one)"
    else
        echo "everyday desktop request not valid (daily mode, the exact E26 profile, block or guard token): GPU off"
        apps_only; nv_clear; sync
        wait_fb; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && { panel_reboot "PhxAMDFB took the panel"; exit 0; }
        release; exit 0
    fi
elif [ -e "$OFF" ]; then
    echo "kill switch present: built-in probes only, no GPU initialization"
    apps_only || exit 1
    # an NVRAM arming without a request (a half-made arming) left PhxAMDFB on the panel, which stays black: clear it
    # and reboot once into the firmware framebuffer
    # only "data was not found" proves it absent; present or any unclear answer: clear it (verified, else a block)
    nvout=$(nvram phxfb-boot 2>&1); nvcode=$?
    NVFAIL=0
    if [ $nvcode = 0 ] || [[ "$nvout" != *'data was not found'* ]]; then nv_clear || NVFAIL=1; sync; fi
    [ "$NVFAIL" = 0 ] && echo "NVRAM verified clear"     # the positive record the guard and watch-now require
    wait_fb; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && { panel_reboot "PhxAMDFB took the panel without a request"; exit 0; }
    release
    # an NVRAM clear that could not be verified holds for the whole boot: no guard, so no arming from this session
    if [ -e "$DAILY_ON" ] && [ "$NVFAIL" = 1 ]; then echo "NVRAM clear not verified: no guard and no arming this boot"
    elif [ -e "$DAILY_ON" ]; then start_guard off || echo "guard did not report ready (GPU-off boot: no re-arm)"; fi
    exit 0
fi
[ "$DESKTOP_ONCE" = 1 ] && STRICT=1
if [ -e "$MARK" ]; then
    echo "previous attempt did not finish: phxboot and PhxAMDFB off"
    daily_block "previous attempt did not finish"
    touch "$OFF"; apps_only; rm -f "$MARK"; nv_clear; sync
    wait_fb; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && { panel_reboot "PhxAMDFB took the panel"; exit 0; }
    release; exit 0
fi
for i in $(seq 1 60); do ioreg -l | grep -q '"phx-build"' && break; sleep 1; done
wait_fb
M2=0; ioreg -rc PhxAMDFB -d0 | grep -q PhxAMDFB && M2=1
ioreg -l | grep -q '"phx-build"' || {
    [ $M2 = 1 ] && m2_fail "PhxBringup not loaded"
    if [ "$STRICT" = 1 ]; then daily_block "PhxBringup not loaded"; nv_clear; sync; fi
    echo "PhxBringup not loaded"; exit 1
}
echo "PhxAMDFB on the panel: $M2"
if [ "$STRICT" = 1 ] && [ "$M2" != 1 ]; then
    echo "one-boot desktop test requires PhxAMDFB; startup remains disabled"
    daily_block "PhxAMDFB not on the panel"
    apps_only; nv_clear; sync; release; exit 1
fi
bringup_fail() {
    echo "bring-up failed: $1; startup disabled until inspection"
    daily_block "bring-up: $1"
    touch "$OFF"; apps_only; sync
    [ "$M2" = 1 ] && m2_fail "$1"
    release; exit 1
}
[ "$DESKTOP_ONCE" = 0 ] || [ "$TIMER" = 1 ] || bringup_fail "one-boot time limit not armed"
touch "$MARK" || bringup_fail "cannot persist attempt marker"
sync
apps_only || bringup_fail "cannot restrict Metal allow list"
if [ "$STRICT" = 1 ]; then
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
    # the everyday guard watches from here on: the counters exist now, the GPU is still untouched
    if [ "$DAILY" = 1 ]; then start_guard daily || bringup_fail "guard not ready"; fi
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
    if [ "$DAILY" = 1 ] && [ "$(sysctl -n debug.phxfb_alias 2>/dev/null)" != 0 ]; then
        m2_fail "everyday desktop needs the BAR copy path (phxfb-alias-off)"
    fi
    sysctl -w debug.nvaccelfb=1 >/dev/null || m2_fail "accelerator arming"; sleep 1
    sysctl -w debug.nvaccel_iop=1 >/dev/null || m2_fail "display pipe enable"
    sysctl -w debug.nvaccelfb=3 >/dev/null || m2_fail "display pipe registration"; sleep 1
    sysctl -w debug.phxagdc=1 >/dev/null || m2_fail "AGDC enable"; sleep 1
    # frames copied with SSE streaming loads (XMM saved around them): 1.0 ms a frame against 2.1 (2026-10-20)
    if [ "$DESKTOP_ONCE" = 1 ]; then
        sysctl -w debug.nvaccel_iop_sse=0 >/dev/null || m2_fail "basic copy mode"
    # everyday desktop: SSE=1 here and again from the profile below (orch-71)
    else
        sysctl -w debug.nvaccel_iop_sse=1 >/dev/null || m2_fail "SSE copy mode"
    fi
    # a copied frame completes on the next VBL tick, as a flip latches: fewer frames presented twice within one refresh
    # and then a skipped one (2026-10-21)
    sysctl -w debug.nvaccel_iop_vsync=1 >/dev/null 2>&1
    # One-boot experiments (RX16 freeze hunt): $G/phxboot-experiment holds name=value lines for a fixed set of display
    # and PM settings, applied here as root before WindowServer opens the panel (a reboot drops the user's sudo, so
    # setting them after login failed). Anything else in the file, or a failed setting, stops the test.
    SETTINGS=""
    [ "$DESKTOP_ONCE" = 1 ] && [ -f "$G/phxboot-experiment" ] && SETTINGS="$G/phxboot-experiment"
    [ "$DAILY" = 1 ] && SETTINGS="$PROFILE"
    if [ -n "$SETTINGS" ]; then
        APPLIED=" "
        while IFS='=' read -r name value || [ -n "$name" ]; do
            case "$name" in ''|'#'*) continue ;; esac
            case "$name" in
                nvaccel_iop_async|nvaccel_surface_gpu_on|nvaccel_iop_vsync|nvaccel_iop_sse|phxagdc|phxfb_alias|phx_pm_ms|\
                phx_pm_mode|phx_pm_gfx_max) ;;
                *) m2_fail "experiment setting $name is not allowed" ;;
            esac
            [[ "$value" =~ ^[0-9]+$ ]] || m2_fail "experiment value for $name is not a number"
            sysctl -w "debug.$name=$value" >/dev/null || m2_fail "experiment setting $name=$value"
            # everyday desktop: each value read back before WindowServer gets the panel (orch-75)
            if [ "$DAILY" = 1 ] && [ "$(sysctl -n "debug.$name" 2>/dev/null)" != "$value" ]; then
                m2_fail "profile $name=$value did not hold"
            fi
            echo "experiment: debug.$name=$value"
            APPLIED="$APPLIED$name "
        done < "$SETTINGS"
        if [ "$DAILY" = 1 ]; then
            for name in phx_pm_ms nvaccel_iop_async nvaccel_iop_sse nvaccel_iop_vsync nvaccel_surface_gpu_on; do
                [[ "$APPLIED" == *" $name "* ]] || m2_fail "daily profile lacks $name"
            done
        fi
    elif [ "$DAILY" = 1 ]; then
        m2_fail "daily profile missing"
    fi
    if [ "$DAILY" = 1 ] && [ "$(sysctl -n debug.phxfb_alias 2>/dev/null)" != 0 ]; then
        m2_fail "everyday desktop lost the BAR copy path"
    fi
    if [ "$DAILY" = 1 ]; then daily_list || m2_fail "cannot set the everyday allow list"
    elif [ "$STRICT" = 1 ]; then desktop_only || m2_fail "cannot set compositor allow list"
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
        [ "$STRICT" = 1 ] && [ "$n" -gt 0 ] && m2_fail "WindowServer report during one-boot test"
        [ $n -ge 3 ] && m2_fail "WindowServer crashed or hung $n times on the 780M"
    done
    pgrep -qx WindowServer || m2_fail "no WindowServer"
    echo "WindowServer pid $(pgrep -x WindowServer), frames on the panel $(sysctl -n debug.nvaccel_iop_ok)"
else
    [ "$STRICT" = 1 ] && bringup_fail "a one-boot or everyday desktop without PhxAMDFB"
    release
    all_apps " (WindowServer stays on the firmware framebuffer)" ""
fi
if [ "$STRICT" = 0 ] && [ -e "$G/phxboot-m2" ]; then
    nvram phxfb-boot=1 && { nv_commit; echo "PhxAMDFB armed for the next boot"; }
fi
rm -f "$MARK"; sync
echo "done $(date '+%T')"

# A GPU hang leaves WindowServer waiting on a fence until watchdogd kills it, and every WindowServer after it hangs the
# same way: the session is logged out and the screen stays black. There is no GPU reset yet, so two WindowServer
# reports within 5 minutes reboot the Mac; three such reboots within an hour take WindowServer off the GPU.
watch_hangs() {
    local base n now first=0
    if [ "$STRICT" = 1 ]; then base=$before
    else base=$(ls $DR | grep -c '^WindowServer-.*\.ips$'); fi
    while sleep 15; do
        if [ "$STRICT" = 1 ]; then n=$(ls $DR | grep -c '^WindowServer[-_]')
        else n=$(ls $DR | grep -c '^WindowServer-.*\.ips$'); fi
        [ $n -gt $base ] || continue
        [ "$STRICT" = 1 ] && m2_fail "WindowServer report after one-boot test startup"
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
