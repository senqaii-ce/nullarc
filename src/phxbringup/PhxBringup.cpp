//
//  PhxBringup.cpp — Phoenix (Radeon 780M, 1002:1900) bring-up kext, step E1.
//
//  Publishes the service the RADV Darwin backend opens (class PhxBringup, user client type 'N48N')
//  and answers ABI v1 selectors 0..8 with the same rules as Mesa's in-process mock kext
//  (src/amd/common/darwin/ac_darwin_mock.c): buffers are kernel/user shared system memory,
//  GPU VA mappings are bookkeeping only, and Submit retires at once without touching the GPU.
//  E1 proves the IOKit transport end to end; E3/E4 put the GPU behind the same calls.
//
//  Boot-arg -phxbringupoff disables it. ReadRegs (MMIO read) is root-only; nothing else touches hardware.
//

#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/pci/IOPCIDevice.h>
#include <libkern/OSAtomic.h>
#include <libkern/sysctl.h>
#include <pexpert/pexpert.h>
#include <sys/sysctl.h>
#include <kern/thread_call.h>
#include <kern/clock.h>

#include "PhxNativeABI.h"
#include "phx_late_trap.h"
#include "phx_display_copy.h"
#include "phx_display_copy_abi.h"
#include "../amd/phx_smu_pm.h"

#define PHX_KEXT_BUILD 63u
#include <sys/proc.h>

// debug.phxbos_flush: how a client's BOs are made coherent around each submission and each completed wait.
// 2 = clflush every line (the bring-up way), 1 = clflushopt (the same lines, pipelined), 0 = none (the GPU maps system
// memory snooped, kPteSysFlags). With clflush, WindowServer spent ~73% of its CPU here and composited ~13 fps; with
// none, 41 fps and no artifacts (2026-10-20), hence the default.
static int gBosFlush = 0;
static volatile SInt64 gBosFlushBytes;
SYSCTL_INT(_debug, OID_AUTO, phxbos_flush, CTLFLAG_RW | CTLFLAG_LOCKED, &gBosFlush, 0,
           "BO cache maintenance per submit/wait: 0 none, 1 clflushopt, 2 clflush");
SYSCTL_QUAD(_debug, OID_AUTO, phxbos_flush_bytes, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gBosFlushBytes,
            "bytes of BOs flushed from the CPU caches");
// debug.phx_hang_ms: a queue holding work whose fence has not moved for this long gets the waves of its oldest
// submission's VMID killed (Linux's gfx_v11_0_ring_soft_recovery), and every wave if it still stands half as long
// again; 0 turns it off. One hung app (Geekbench's OpenCL Feature Matching, 2026-10-26) otherwise froze WindowServer
// until its watchdog took the session down; a spinning wave killed this way by hand freed the queue in place.
static int gHangMs = 3000;
static volatile SInt32 gHangKills;
SYSCTL_INT(_debug, OID_AUTO, phx_hang_ms, CTLFLAG_RW | CTLFLAG_LOCKED, &gHangMs, 0,
           "ms without progress before a hung submission's waves are killed (0 off)");
SYSCTL_INT(_debug, OID_AUTO, phx_hang_kills, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gHangKills, 0,
           "hung submissions whose waves were killed");
// debug.phx_pm_*: SMU 13.0.4 power management. Every phx_pm_ms the SMU copies its metrics table (SmuMetrics_t) into
// one VRAM page (Linux smu_cmn_update_table) and the values below are refreshed. phx_pm_mode picks the GFX clock policy:
// 0 = leave the PMFW defaults (telemetry only), 1 = auto (Linux AMD_DPM_FORCED_LEVEL_AUTO: HardMin = min, SoftMax = max,
// the PMFW scales inside), 2 = governor (the kext moves SoftMax with the GFX load, for PMFWs that do not scale on their
// own). phx_pm_gfx_max lowers the ceiling (MHz, 0 = the PMFW's DPM table). The floor is always the PMFW's own minimum:
// a HardMin above it keeps the PMFW from pulling GFXCLK down when the package reaches its PPT/TDC limits, and on battery
// the EC then cut the power (ACEMAGIC RX16, 2026-11-12: twice, HardMin 2600 under GPU load, ThrottlerStatus
// FPPT|SPPT|TDC_VDD, package peaks ~60 W; the same load with the PMFW's own choice ran through).
static int gPmMs = 250;
static int gPmMode = 0;
static int gPmGfxMax = 0;
static int gPmUp = 70;          // governor: GFX busy % that goes straight to the top of the range
static int gPmTarget = 50;      // governor: busy % a lower cap is sized for (cap = cap * busy / target)
static int gPmStepDown = 300;   // governor: MHz the cap may fall per tick
// debug.phx_pm_gfxoff: GFXOFF as Linux does it on GC 11.0.1 (gfx_v11_0_set_powergating_state): RLC_PG_CNTL
// GFX_POWER_GATING_ENABLE + RLC_PG_DELAY_3 inside RLC safe mode, then SMU AllowGfxOff; the PMFW powers GFX down when it
// idles and back up on a doorbell. Every GC register access of this kext (VM context binding, TLB invalidation, wave
// kill, register reads) runs between DisallowGfxOff and a delayed AllowGfxOff (Linux amdgpu_gfx_off_ctrl).
static int gPmGfxoff = 0;
static int gPmGfxoffDelayMs = 100;
// debug.phx_pm_cg: GFX clock gating as Linux sets it on GC 11.0.1 (gfx_v11_0_update_gfx_clock_gating): medium grain
// (RLC_CGTT_MGCG_OVERRIDE) and coarse grain + light sleep (RLC_CGCG_CGLS_CTRL and _3D), the CP's WPTR poll and GUI idle
// interrupts CGCG waits on, and SDMA0's CGCG, inside RLC safe mode. The bring-up leaves every override set, so the GFX
// clocks never stopped: idle package power 8.0 W -> 6.5 W on AC with it on (2026-11-13; luuumi-dev/nullarc#14 saw
// 8.8 -> 6.75 W). Checked every few seconds and set again if a GPU re-init cleared it. 0 restores the old values.
static int gPmCg = 1;
static struct {
    int state;                  // 0 not started, 1 running, -1 not SMU 13.0.4, -2 no VRAM window, -3 driver table refused, -4 gave up
    int dpmMin, dpmMax;         // the PMFW's GFX range (DpmClocks_t MinGfxClk / MaxGfxClk)
    int gfxclk, gfxclkAvg, busy, busyAvg, fclkAvg, socclk, memclk;
    int socketMw, socketMwAvg, coreMwAvg, apuMw, vddMw, socMw;
    int gfxTemp, socTemp, throttler, c0;
    int hardMin, softMax;       // what the kext last sent (0 = nothing)
    int updates, errors, vramWasZero;
    int gfxoffState;            // 0 off, 1 GFX may power down (AllowGfxOff sent), 2 held on by a register access
    int gfxWakes, gfxAllows;
    int cgState, cgApplies;     // clock gating: 1 on, 0 off; times it was (re)applied    // DisallowGfxOff / AllowGfxOff messages sent
} gPm;
SYSCTL_INT(_debug, OID_AUTO, phx_pm_ms, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmMs, 0, "SMU metrics period, ms (0 off)");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_mode, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmMode, 0,
           "GFX clock policy: 0 PMFW defaults, 1 auto range, 2 kext governor");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_gfx_max, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmGfxMax, 0, "GFX ceiling, MHz (0 DPM table)");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_up, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmUp, 0, "governor: busy % that jumps to max");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_target, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmTarget, 0, "governor: busy % to size the cap for");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_gfxoff, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmGfxoff, 0,
           "GFXOFF: 1 lets the PMFW power GFX down when idle (RLC power gating + AllowGfxOff)");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_gfxoff_delay_ms, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmGfxoffDelayMs, 0,
           "GFXOFF: ms after the last GC register access before AllowGfxOff again");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_step_down, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmStepDown, 0, "governor: MHz down per tick");
#define PHX_PM_RO(name, field, desc) \
    SYSCTL_INT(_debug, OID_AUTO, name, CTLFLAG_RD | CTLFLAG_LOCKED, &gPm.field, 0, desc)
PHX_PM_RO(phx_pm_state, state, "1 running, 0 not started, <0 off (see PhxBringup log)");
PHX_PM_RO(phx_pm_dpm_min, dpmMin, "PMFW GFX minimum, MHz");
PHX_PM_RO(phx_pm_dpm_max, dpmMax, "PMFW GFX maximum, MHz");
PHX_PM_RO(phx_pm_gfxclk, gfxclk, "GFX clock, MHz");
PHX_PM_RO(phx_pm_gfxclk_avg, gfxclkAvg, "GFX clock, filtered, MHz");
PHX_PM_RO(phx_pm_busy, busy, "GFX activity, %");
PHX_PM_RO(phx_pm_busy_avg, busyAvg, "GFX activity, filtered, %");
PHX_PM_RO(phx_pm_fclk_avg, fclkAvg, "fabric clock, filtered, MHz");
PHX_PM_RO(phx_pm_socclk, socclk, "SoC clock, MHz");
PHX_PM_RO(phx_pm_memclk, memclk, "memory clock, MHz");
PHX_PM_RO(phx_pm_socket_mw, socketMw, "package power, mW");
PHX_PM_RO(phx_pm_socket_mw_avg, socketMwAvg, "package power, filtered, mW");
PHX_PM_RO(phx_pm_core_mw_avg, coreMwAvg, "CPU cores power, filtered, mW");
PHX_PM_RO(phx_pm_apu_mw, apuMw, "APU power, mW");
PHX_PM_RO(phx_pm_vdd_mw, vddMw, "VDDCR_VDD rail power, mW");
PHX_PM_RO(phx_pm_soc_mw, socMw, "VDDCR_SOC rail power, mW");
PHX_PM_RO(phx_pm_gfx_temp, gfxTemp, "GFX temperature, centi-C");
PHX_PM_RO(phx_pm_soc_temp, socTemp, "SoC temperature, centi-C");
PHX_PM_RO(phx_pm_throttler, throttler, "ThrottlerStatus bits");
PHX_PM_RO(phx_pm_c0, c0, "mean AverageCoreC0Residency of the 8 cores (PMFW units)");
PHX_PM_RO(phx_pm_hardmin, hardMin, "GFX HardMin last sent, MHz");
PHX_PM_RO(phx_pm_softmax, softMax, "GFX SoftMax last sent, MHz");
PHX_PM_RO(phx_pm_updates, updates, "metrics tables read");
PHX_PM_RO(phx_pm_errors, errors, "SMU messages that failed");
PHX_PM_RO(phx_pm_vram_was_zero, vramWasZero, "the table page was clear before first use");
PHX_PM_RO(phx_pm_gfxoff_state, gfxoffState, "0 off, 1 GFX may power down, 2 held on for a register access");
PHX_PM_RO(phx_pm_gfx_wakes, gfxWakes, "DisallowGfxOff sent (GC register access while GFXOFF was allowed)");
PHX_PM_RO(phx_pm_gfx_allows, gfxAllows, "AllowGfxOff sent");
PHX_PM_RO(phx_pm_cg_state, cgState, "GFX clock gating: 1 on, 0 off");
PHX_PM_RO(phx_pm_cg_applies, cgApplies, "times GFX clock gating was (re)applied");
SYSCTL_INT(_debug, OID_AUTO, phx_pm_cg, CTLFLAG_RW | CTLFLAG_LOCKED, &gPmCg, 0, "GFX clock gating (MGCG + CGCG/CGLS): 1 on, 0 off");
static struct sysctl_oid *const kPmOids[] = {
    &sysctl__debug_phx_pm_ms, &sysctl__debug_phx_pm_mode, &sysctl__debug_phx_pm_gfx_max,
    &sysctl__debug_phx_pm_up, &sysctl__debug_phx_pm_target, &sysctl__debug_phx_pm_step_down,
    &sysctl__debug_phx_pm_state, &sysctl__debug_phx_pm_dpm_min, &sysctl__debug_phx_pm_dpm_max,
    &sysctl__debug_phx_pm_gfxclk, &sysctl__debug_phx_pm_gfxclk_avg, &sysctl__debug_phx_pm_busy,
    &sysctl__debug_phx_pm_busy_avg, &sysctl__debug_phx_pm_fclk_avg, &sysctl__debug_phx_pm_socclk,
    &sysctl__debug_phx_pm_memclk, &sysctl__debug_phx_pm_socket_mw, &sysctl__debug_phx_pm_socket_mw_avg,
    &sysctl__debug_phx_pm_core_mw_avg, &sysctl__debug_phx_pm_apu_mw, &sysctl__debug_phx_pm_vdd_mw,
    &sysctl__debug_phx_pm_soc_mw, &sysctl__debug_phx_pm_gfx_temp, &sysctl__debug_phx_pm_soc_temp,
    &sysctl__debug_phx_pm_throttler, &sysctl__debug_phx_pm_c0, &sysctl__debug_phx_pm_hardmin,
    &sysctl__debug_phx_pm_softmax, &sysctl__debug_phx_pm_updates, &sysctl__debug_phx_pm_errors,
    &sysctl__debug_phx_pm_vram_was_zero, &sysctl__debug_phx_pm_gfxoff, &sysctl__debug_phx_pm_gfxoff_delay_ms,
    &sysctl__debug_phx_pm_gfxoff_state, &sysctl__debug_phx_pm_gfx_wakes, &sysctl__debug_phx_pm_gfx_allows,
    &sysctl__debug_phx_pm_cg_state, &sysctl__debug_phx_pm_cg_applies, &sysctl__debug_phx_pm_cg,
};
// GC 11.0.1 registers (segment 0 base 0x1260, segment 1 base 0xa000)
static constexpr uint32_t kRegSqCmd = 0x1260 + 0x111b, kRegRlcSafeMode = 0xa000 + 0x0980;
static constexpr uint32_t kRegRlcPgCntl = 0xa000 + 0x4c43, kRegRlcPgDelay3 = 0xa000 + 0x4c78;
static constexpr uint32_t kRlcPgGfxPowerGating = 1u << 0, kRlcPgSmuHandshakeDisable = 1u << 23;
static constexpr uint32_t kRlcPgDelay3Gc1101 = 0x1388;     // RLC_PG_DELAY_3_DEFAULT_GC_11_0_1 (CGPG hysteresis)
static constexpr uint32_t kGcRegFirst = 0x1260, kGcRegEnd = 0x12000;   // GC segments 0 and 1 (dwords)
static volatile UInt32 gSysctlUp;

// psp_gfx_rb_frame (64 B) — the ring entry the PSP reads. Only 5 fields are set; the rest stay zero
// (Linux amdgpu_psp.c:3485: a non-zero cmd_buf_size makes the PSP silently drop the frame).
struct PhxGfxRbFrame {
    uint32_t cmd_buf_addr_lo, cmd_buf_addr_hi, cmd_buf_size;
    uint32_t fence_addr_lo, fence_addr_hi, fence_value;
    uint32_t sid_lo, sid_hi;
    uint8_t vmid, frame_type, reserved1[2];
    uint32_t reserved2[7];
} __attribute__((packed));
static_assert(sizeof(PhxGfxRbFrame) == 64, "PhxGfxRbFrame must be 64 B");

// Canned "phoenix" table (Mesa amdgpu_devices.c): GB_ADDR_CONFIG and GC 11.0.1.
static constexpr uint32_t kGbAddrConfig = 0x00000242;
static constexpr uint32_t kGcVersion = (11u << 16) | (0u << 8) | 1u;

// Pools reported to RADV. E1 backs every BO with system memory, so these are budgets, not hardware; a CPU mapping of
// any BO is its own pages (clientMemoryForType), never BAR0. Build 37 gave each client 256 MiB CPU-visible + 1.5 GiB
// + 512 MiB GTT: WindowServer filled them with 1.27 GiB of images after 2.5 h, texture creation failed and CoreDisplay
// aborted (2026-11-13 00:59), and Safari's GPU process ran the visible pool dry playing video, so RADV's shader arena
// got no memory and radv_shader_create returned NULL into a crash. The machine itself (16 GiB, 4 GiB carve-out) has
// room: per-client budgets are larger now, and gMemCapMb bounds what all clients wire together.
static constexpr uint64_t kVisTotal = 1024ull << 20;
static constexpr uint64_t kHiTotal = 3072ull << 20;
static constexpr uint64_t kGttCap = 2048ull << 20;
static constexpr uint64_t kGttMaxBo = 512ull << 20;

// debug.phx_mem_*: wired BO memory across every client (BOs and host imports), its cap, and why allocations were
// refused, so a "VRAM full" in an app can be traced to the limit that said no.
static volatile SInt64 gMemBytes, gMemPeak;
static int gMemCapMb = 6144;
static volatile SInt32 gMemRefVis, gMemRefHi, gMemRefGtt, gMemRefCap, gMemRefHandles, gMemRefMaps, gMemRefPt,
    gMemRefAlloc, gMemRefHost, gMemRefLogged, gMemDeferred, gMemCloseBusy;
static volatile SInt32 gDmaUnsafe, gTlbTimeouts, gMemQuarantined;
static volatile SInt32 gMemDeadMaps, gMemDeadTotal, gMemMapWaits, gMemMapRefused;   // B-49 deferred unmapping
static volatile SInt32 gMemQuarantineTotal, gMemReclaimed;
static constexpr uint32_t kTlbTimeoutUs = 100000; // amdgpu's normal ACK budget, measured by elapsed time here
static volatile SInt32 gTlbSlowAcks, gTlbMaxUs, gFenceRejects;
SYSCTL_QUAD(_debug, OID_AUTO, phx_mem_bytes, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gMemBytes,
            "bytes of BOs and host imports held by all clients");
SYSCTL_QUAD(_debug, OID_AUTO, phx_mem_peak, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gMemPeak, "peak of phx_mem_bytes");
SYSCTL_INT(_debug, OID_AUTO, phx_mem_cap_mb, CTLFLAG_RW | CTLFLAG_LOCKED, &gMemCapMb, 0,
           "MiB all clients may hold together (0 no cap)");
#define PHX_MEM_RO(name, var, desc) SYSCTL_INT(_debug, OID_AUTO, name, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&var, 0, desc)
PHX_MEM_RO(phx_mem_ref_vis, gMemRefVis, "VRAM BOs refused: the client's CPU-visible pool was full");
PHX_MEM_RO(phx_mem_ref_hi, gMemRefHi, "VRAM BOs refused: both of the client's VRAM pools were full");
PHX_MEM_RO(phx_mem_ref_gtt, gMemRefGtt, "GTT BOs refused: the client's GTT pool was full or the BO too big");
PHX_MEM_RO(phx_mem_ref_cap, gMemRefCap, "BOs refused by phx_mem_cap_mb");
PHX_MEM_RO(phx_mem_ref_handles, gMemRefHandles, "BOs refused: the client had no free handle");
PHX_MEM_RO(phx_mem_ref_maps, gMemRefMaps, "GPU mappings refused: the client had no free map slot");
PHX_MEM_RO(phx_mem_ref_pt, gMemRefPt, "GPU mappings refused: the client's page tables were full");
PHX_MEM_RO(phx_mem_ref_alloc, gMemRefAlloc, "BOs refused: the kernel had no memory for them");
PHX_MEM_RO(phx_mem_ref_host, gMemRefHost, "host imports refused: the client's import budget was full");
PHX_MEM_RO(phx_mem_deferred, gMemDeferred, "BO frees deferred since boot (cumulative, not currently held BOs)");
PHX_MEM_RO(phx_mem_close_busy, gMemCloseBusy, "clients closed while the GPU was still running their work after the wait");
PHX_MEM_RO(phx_mem_dead_maps, gMemDeadMaps, "GPU mappings dropped by open clients but kept until the GPU retires their work");
PHX_MEM_RO(phx_mem_dead_total, gMemDeadTotal, "GPU mappings whose removal was deferred since boot (B-49)");
PHX_MEM_RO(phx_mem_map_waits, gMemMapWaits, "GPU mappings that waited for a dropped mapping's work to retire");
PHX_MEM_RO(phx_mem_map_refused, gMemMapRefused, "GPU mappings refused: a dropped mapping over the range could not be removed");
PHX_MEM_RO(phx_dma_unsafe, gDmaUnsafe, "1: DMA safety lost; submissions stopped and memory held until reboot");
PHX_MEM_RO(phx_tlb_timeouts, gTlbTimeouts, "GPUVM invalidations without an acknowledgement");
PHX_MEM_RO(phx_tlb_slow_acks, gTlbSlowAcks, "successful GPUVM invalidations taking at least 1 ms");
PHX_MEM_RO(phx_tlb_max_us, gTlbMaxUs, "longest observed GPUVM acknowledgement wait, microseconds");
PHX_MEM_RO(phx_fence_rejects, gFenceRejects, "queue fence readings refused: not a pending submission of that queue (B-54)");
PHX_MEM_RO(phx_mem_quarantined, gMemQuarantined, "closed clients whose GPU memory is still held");
PHX_MEM_RO(phx_mem_quarantine_total, gMemQuarantineTotal, "closed clients placed in quarantine since boot");
PHX_MEM_RO(phx_mem_reclaimed, gMemReclaimed, "quarantined clients reclaimed after retirement and TLB acknowledgement");
// debug.phx_gpu_state: the queue/power state the driver last published under gpuLock, read without any register
// access, for the wake helper (B-45). A GRBM_STATUS read alone cannot tell "never brought up", "frozen for a sleep"
// and "frozen but never powered off" apart.
enum : int {
    kGpuStCompute = 1,      // compute queue adopted
    kGpuStGfx = 2,          // gfx queue adopted
    kGpuStSleeping = 4,     // sleep drain started and no wake callback yet
    kGpuStSuspended = 8,    // submissions held until the bring-up adopts the queues again
    kGpuStDmaUnsafe = 16,   // DMA safety lost (failDma): submissions stopped until reboot
    kGpuStHeld = 32,        // closed-client memory still held (quarantine)
    kGpuStValid = 64,       // always set: the driver exports this state (b61 and later)
};
static volatile SInt32 gGpuState, gGpuFreezes, gGpuResumes, gSubmitWaits, gSubmitBusy;
static void publishGpuState(bool compute, bool gfx, bool sleeping, bool suspended) {
    __atomic_store_n(&gGpuState, (compute ? kGpuStCompute : 0) | (gfx ? kGpuStGfx : 0) |
                                     (sleeping ? kGpuStSleeping : 0) | (suspended ? kGpuStSuspended : 0),
                     __ATOMIC_RELEASE);
}
static int sysctlGpuState SYSCTL_HANDLER_ARGS {
    int v = __atomic_load_n(&gGpuState, __ATOMIC_ACQUIRE) | kGpuStValid;
    if (__atomic_load_n(&gDmaUnsafe, __ATOMIC_ACQUIRE))
        v |= kGpuStDmaUnsafe;
    if (__atomic_load_n(&gMemQuarantined, __ATOMIC_ACQUIRE) > 0)
        v |= kGpuStHeld;
    return sysctl_handle_int(oidp, &v, 0, req);
}
SYSCTL_PROC(_debug, OID_AUTO, phx_gpu_state, CTLTYPE_INT | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0, sysctlGpuState, "I",
            "1 compute, 2 gfx queue adopted, 4 sleeping, 8 submissions held for re-adoption, 16 DMA unsafe, "
            "32 closed-client memory held, 64 valid");
PHX_MEM_RO(phx_gpu_freezes, gGpuFreezes, "sleeps that froze the GPU queues since boot");
PHX_MEM_RO(phx_gpu_resumes, gGpuResumes, "re-adoptions that released held submissions since boot");
PHX_MEM_RO(phx_submit_waits, gSubmitWaits, "submissions that waited for ring, history or hardware VMID capacity");
PHX_MEM_RO(phx_submit_busy, gSubmitBusy, "submissions refused after the two-second capacity wait");
// debug.phx_reclaim_probe (0 by default; writing needs root): test support for B-40. When 1, a closed client's held
// BO whose first 16 bytes are kReclaimMarker is read once more after its last fence retired and the TLB ACK, just
// before it is released: bytes 16..19 hold the slot count (1..64), 20..23 the expected value, and slot i's first word
// is at 256 * (i + 1). Only such marked buffers, and only those words, are read. The GPU's system-memory accesses
// are snooped, so readBytes sees what the GPU wrote. Proves that work which ran after the client's death landed in
// the pages still held for it, not in pages already handed back.
static const uint8_t kReclaimMarker[16] = {'P', 'H', 'X', '-', 'R', 'E', 'C', 'L', 'A', 'I', 'M', '-', 'T', 'E', 'S', 'T'};
static int gReclaimProbe = 0;
static volatile SInt32 gReclaimProbeHits, gReclaimProbeSlots, gReclaimProbeGood;
SYSCTL_INT(_debug, OID_AUTO, phx_reclaim_probe, CTLFLAG_RW | CTLFLAG_LOCKED, &gReclaimProbe, 0,
           "1: read marked test buffers of reclaimed clients just before release (test support)");
PHX_MEM_RO(phx_reclaim_probe_hits, gReclaimProbeHits, "marked test buffers read just before reclamation");
PHX_MEM_RO(phx_reclaim_probe_slots, gReclaimProbeSlots, "slots in the last marked buffer");
PHX_MEM_RO(phx_reclaim_probe_good, gReclaimProbeGood, "slots of the last marked buffer holding the expected value");
static struct sysctl_oid *const kMemOids[] = {
    &sysctl__debug_phx_gpu_state, &sysctl__debug_phx_gpu_freezes, &sysctl__debug_phx_gpu_resumes,
    &sysctl__debug_phx_submit_waits, &sysctl__debug_phx_submit_busy,
    &sysctl__debug_phx_reclaim_probe, &sysctl__debug_phx_reclaim_probe_hits,
    &sysctl__debug_phx_reclaim_probe_slots, &sysctl__debug_phx_reclaim_probe_good,
    &sysctl__debug_phx_dma_unsafe, &sysctl__debug_phx_tlb_timeouts, &sysctl__debug_phx_mem_quarantined,
    &sysctl__debug_phx_tlb_slow_acks, &sysctl__debug_phx_tlb_max_us, &sysctl__debug_phx_fence_rejects,
    &sysctl__debug_phx_mem_quarantine_total, &sysctl__debug_phx_mem_reclaimed,
    &sysctl__debug_phx_mem_bytes, &sysctl__debug_phx_mem_peak, &sysctl__debug_phx_mem_cap_mb,
    &sysctl__debug_phx_mem_ref_vis, &sysctl__debug_phx_mem_ref_hi, &sysctl__debug_phx_mem_ref_gtt,
    &sysctl__debug_phx_mem_ref_cap, &sysctl__debug_phx_mem_ref_handles, &sysctl__debug_phx_mem_ref_maps,
    &sysctl__debug_phx_mem_ref_pt, &sysctl__debug_phx_mem_ref_alloc, &sysctl__debug_phx_mem_ref_host,
    &sysctl__debug_phx_mem_deferred, &sysctl__debug_phx_mem_close_busy,
    &sysctl__debug_phx_mem_dead_maps, &sysctl__debug_phx_mem_dead_total, &sysctl__debug_phx_mem_map_waits,
    &sysctl__debug_phx_mem_map_refused,
};
// Counts a refusal; the first few are logged with the calling process (externalMethod runs on the caller's thread).
static void memRefused(volatile SInt32 *counter, const char *why, uint64_t size) {
    OSIncrementAtomic(counter);
    if (OSIncrementAtomic(&gMemRefLogged) < 32) {
        char name[32] = {};
        proc_selfname(name, sizeof(name));
        IOLog("PhxBringup: %s refused %llu KiB for %s[%d] (all clients hold %lld MiB, cap %d MiB)\n", why,
              (unsigned long long)(size >> 10), name, proc_selfpid(), (long long)(gMemBytes >> 20), gMemCapMb);
    }
}
// Takes size from the all-client budget; false (counted) when the cap says no.
static bool memCharge(uint64_t size) {
    const int capMb = gMemCapMb;
    if (capMb > 0 && static_cast<uint64_t>(gMemBytes) + size > (static_cast<uint64_t>(capMb) << 20)) {
        memRefused(&gMemRefCap, "phx_mem_cap_mb", size);
        return false;
    }
    const SInt64 now = OSAddAtomic64(static_cast<SInt64>(size), &gMemBytes) + static_cast<SInt64>(size);
    for (SInt64 peak = gMemPeak; now > peak; peak = gMemPeak)
        if (OSCompareAndSwap64(static_cast<UInt64>(peak), static_cast<UInt64>(now), reinterpret_cast<volatile UInt64 *>(&gMemPeak)))
            break;
    return true;
}
static void memUncharge(uint64_t size) {
    OSAddAtomic64(-static_cast<SInt64>(size), &gMemBytes);
}
static constexpr uint64_t kHostCap = 4096ull << 20, kHostMaxBo = 1024ull << 20;   // host imports, per client
static constexpr uint64_t kVaMask = (1ull << 48) - 1;
static constexpr int kMaxMaps = 4096;

static bool vaCanonical(uint64_t va) {
    uint64_t top = va >> 47;
    return top == 0 || top == 0x1FFFF;
}

// These ownership records outlive a closed user client. Moving its existing arrays
// into VmCtx needs no allocation, retains host-page wiring, and avoids a client/provider
// retain cycle. Mapping metadata is unnecessary once the whole context is invalidated.
struct PhxBo {
    IOMemoryDescriptor *md;
    uint64_t size;
    uint32_t domain, bits;
    uint8_t *kva;
    bool host;
    bool exported;   // handed to user space by clientMemoryForType: the late-write trap leaves it alone
};
struct PhxZombie {
    IOMemoryDescriptor *md;
    uint64_t size, seq;
    bool host;
    uint8_t *kva;
    bool exported;
    uint32_t handle;   // the BO's handle, for the late-write trap's record
};
static constexpr uint32_t kPhxMaxZombies = 1024;
struct PhxHeldMemory {
    PhxBo *bos;
    PhxZombie *zombies;
    uint32_t nZombies;
    uint64_t lastSeq;
    int pid;
    bool active;
};

// debug.phx_reclaim_probe: see kReclaimMarker. Reads nothing unless enabled and the buffer starts with the marker.
static void reclaimProbe(IOMemoryDescriptor *md, uint64_t size, int pid) {
    if (!__atomic_load_n(&gReclaimProbe, __ATOMIC_RELAXED) || !md || size < 512)
        return;
    uint8_t head[24];
    if (md->readBytes(0, head, sizeof(head)) != sizeof(head) || memcmp(head, kReclaimMarker, sizeof(kReclaimMarker)))
        return;
    uint32_t count, expected;
    memcpy(&count, head + 16, sizeof(count));
    memcpy(&expected, head + 20, sizeof(expected));
    if (count == 0 || count > 64 || 256ull * (count + 1) > size)
        return;
    uint32_t good = 0, lo = 0xffffffffu, hi = 0;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t v = 0;
        if (md->readBytes(256ull * (i + 1), &v, sizeof(v)) != sizeof(v))
            continue;
        good += v == expected;
        lo = v < lo ? v : lo;
        hi = v > hi ? v : hi;
    }
    gReclaimProbeSlots = static_cast<SInt32>(count);   // before the hit count, which a test polls
    gReclaimProbeGood = static_cast<SInt32>(good);
    OSIncrementAtomic(&gReclaimProbeHits);
    IOLog("PhxBringup: reclaim probe pid %d: %u/%u slots == %u (min %u, max %u) before release\n", pid, good, count,
          expected, lo, hi);
}

// Called only after the provider has proved retirement + invalidation and detached
// this record under gpuLock. Descriptor completion/release must happen outside that lock.
static void releaseHeldMemory(const PhxHeldMemory &held) {
    if (held.bos) {
        for (uint32_t h = 1; h < PHXN_MAX_BOS; h++) {
            const PhxBo &b = held.bos[h];
            if (!b.md)
                continue;
            reclaimProbe(b.md, b.size, held.pid);
            if (b.host)
                b.md->complete();
            b.md->release();
            memUncharge(b.size);
        }
        IOFree(held.bos, sizeof(PhxBo) * PHXN_MAX_BOS);
    }
    if (held.zombies) {
        for (uint32_t i = 0; i < held.nZombies; i++) {
            const PhxZombie &z = held.zombies[i];
            if (z.host)
                z.md->complete();
            z.md->release();
            memUncharge(z.size);
        }
        IOFree(held.zombies, sizeof(PhxZombie) * kPhxMaxZombies);
    }
}

class PhxBringup : public IOService {
    OSDeclareDefaultStructors(PhxBringup)
public:
    bool start(IOService *provider) override;
    void stop(IOService *provider) override;
    IOReturn newUserClient(task_t owningTask, void *securityID, UInt32 type, IOUserClient **handler) override;

    bool claimSession();
    void releaseSession();
    IOReturn readRegs(uint32_t first, uint32_t count, uint32_t *out);
    IOReturn vramRead(uint32_t byteOff, uint32_t count, uint32_t *out);
    IOReturn writeReg(uint32_t reg, uint32_t value, uint32_t *readback);
    IOReturn vramWrite(uint32_t byteOff, uint32_t value);
    IOReturn doorbellWrite(uint64_t byteOff, uint64_t value);
    IOReturn sysMem(uint64_t op, uint64_t a, uint64_t b, uint64_t *out0, uint64_t *out1);
    IOReturn smuMessage(uint32_t msg, uint32_t arg, uint32_t *resp, uint32_t *argAfter);
    IOReturn pspRing(uint32_t op, uint64_t carveOffset, uint64_t out[4]);
    IOReturn pspSubmit(uint32_t cmdId, uint64_t out[4]);
    IOReturn fwStage(uint32_t dstOffset, const void *bytes, uint32_t len);
    IOReturn loadIpFw(uint32_t fwType, uint32_t fwBufOffset, uint32_t size, uint64_t out[4]);
    IOReturn pspCtl(uint32_t op, uint32_t arg, uint64_t out[4]);
    IOReturn pspRaw(uint32_t cmdId, const uint32_t words[6], uint64_t out[4]);
    bool debugEnabled() const { return debug; }
    // E8: GPU execution. The userspace bring-up maps MES queues (compute = 0, gfx = 1) and hands them over (adoptQueue);
    // user BOs are then mapped into the VMID 8 page table and SUBMIT writes INDIRECT_BUFFERs into the queue's ring.
    IOReturn adoptQueue(const uint64_t in[6]);
    IOReturn claimAccel();
    bool gpuReady() const {
        if (!gpuLock)
            return false;
        IOLockLock(gpuLock);
        const bool ready = gpuReadyLocked();
        IOLockUnlock(gpuLock);
        return ready;
    }
    // Entering or in a system sleep: the queues stay "ready" (re-adopted after the wake) but the hardware is off
    // limits. A hint for deferring; vmUnmap checks it again under gpuLock.
    bool gpuParked() const { return suspended || isSleeping; }
    // a queue counts as adopted only if it was adopted again after the last sleep freeze
    void publishGpuStateLocked() const {
        publishGpuState(gq[0].ready && !gq[0].stale, gq[1].ready && !gq[1].stale, isSleeping, suspended);
    }
    // one GPUVM context (VMID 8..15) per client process: RADV instances allocate VAs independently
    uint32_t vmidAlloc();
    bool vmidFree(uint32_t vmid, uint64_t lastSeq);
    bool holdVmMemory(uint32_t handle, uint64_t lastSeq, int pid,
                      PhxBo *&bos, PhxZombie *&zombies, uint32_t &nZombies);
    bool dmaSafe() const { return __atomic_load_n(&gDmaUnsafe, __ATOMIC_ACQUIRE) == 0; }
    void failDma(uint32_t handle, const char *reason);
    // B-54 late-write trap (phx_late_trap.h): a released driver-only buffer is watched before its pages go back
    bool lateTrapTake(IOMemoryDescriptor *md, uint8_t *kva, uint64_t size, int pid, uint32_t handle);
    void lateTrapSweep(bool force);
    // B-47 display copy (orch-120, phx_display_copy.h): the GPU copies finished frames into the scan-out
    IOReturn displayCopySetup(uint64_t scanoutPhys, uint32_t width, uint32_t height, uint32_t pitch);
    IOReturn displayCopy(IOMemoryDescriptor *src, uint64_t srcBytes, uint32_t srcPitch, uint32_t width, uint32_t height);
    IOReturn dcRun(uint64_t srcVa, uint32_t srcPitch, uint64_t dstVa, uint32_t dstPitch, uint32_t rowBytes, uint32_t height);
    bool dcSelfTest();
    bool dcEnsureContext();
    IOReturn dcRunSelfTest();
    bool dcScanoutMatches(uint64_t phys, uint32_t width, uint32_t height, uint32_t pitch);
    IOReturn callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4) override;
    IOReturn vmMap(uint32_t vmid, uint64_t va, IOMemoryDescriptor *md, uint64_t off, uint64_t size, uint32_t pageFlags);
    IOReturn vmUnmap(uint32_t vmid, uint64_t va, uint64_t size);
    IOReturn gpuSubmit(uint32_t vmid, bool gfx, const uint64_t *ibVa, const uint32_t *ibDw, uint32_t n, uint64_t *seq,
                       bool memSync = false);
    uint64_t gpuRetired() const;
    const phx_topology *capturedTopology() const { return topology; }
    IOReturn setPowerState(unsigned long ordinal, IOService *whichDevice) override;
    void systemWillShutdown(IOOptionBits specifier) override;
    // GPUVM faults: the faulting access goes to a page of our own instead of stopping the GPU, and every fault is
    // recorded with the process and mapping it belongs to (vmFaultSetup after a bring-up, vmFaultCheck from the tick)
    void vmFaultSetup();
    void vmFaultCheck();
    // orch-109: the fault setup as read back from the hardware. Work is accepted only while it is verified.
    enum : uint32_t { kFaultUnverified = 0, kFaultRedirect = 1, kFaultStop = 2 };
    bool faultModeVerified() const { return faultMode != kFaultUnverified; }
    bool faultRegsHold() const;
    void faultLostLocked();
    void vmFaultVerify();
    uint32_t hwVmidCtx(uint32_t vmid) const {
        return vmid >= 8 && vmid < 16 ? hwv[vmid - 8].ctx : 0;
    }

private:
    // display copy state (orch-120): its own GPU context, command buffer and scan-out mapping; dcLock serialises copies
    uint32_t dcCtx{0};
    IOBufferMemoryDescriptor *dcIb{nullptr};
    IOMemoryDescriptor *dcDst{nullptr};
    IOLock *dcLock{nullptr};
    uint64_t dcOff{0}, dcBytes{0};
    uint32_t dcW{0}, dcH{0}, dcPitch{0};
    IOBufferMemoryDescriptor *faultPage{nullptr};
    uint64_t faultPagePhys{0};
    uint32_t faultMode{kFaultUnverified};          // gpuLock held to change it
    uint32_t faultDefLo{0}, faultDefHi{0}, faultCntl{0};   // the values verified by the last setup
    uint32_t rreg(uint32_t reg) const;
    void wreg(uint32_t reg, uint32_t value) const;
    uint32_t smuPoll() const;
    bool pspWaitTos(uint32_t timeoutMs) const;
    IOReturn pspRunCmd(uint32_t cmdId, const uint32_t *unionWords, uint32_t nWords, uint64_t out[4]);
    void hdpFlush() const;
    void readFbLayout();
    void clearRing();

    const phx_topology *topology{nullptr};
    bool isSleeping{false};
    // From system sleep until the queues are adopted again after the wake: submissions wait, the retired sequence is
    // frozen at what the GPU had finished before the power went.
    volatile bool suspended{false};
    uint64_t retiredAtSleep{0};
    char resumeEvent{0};   // what gpuSubmit() sleeps on
    IOPCIDevice *pci{nullptr};
    IOMemoryMap *mmio{nullptr};
    IOLock *smuLock{nullptr};
    // UMA carve-out ("VRAM"): GPU MC address range and the system physical address behind it.
    uint64_t fbMcBase{0}, fbSize{0}, fbPhys{0};
    // BAR0 framebuffer aperture: the CPU window into the first fbAperLen bytes of VRAM. It is an MMIO
    // region above system RAM (phys 0x8_2040_0000 here, 256 MiB), so CPU writes through it reach the
    // GPU's local memory and never the macOS heap. This is how the PSP ring is initialised.
    IOMemoryMap *fbAper{nullptr};
    IOMemoryMap *doorbellMap{nullptr}; // BAR2: doorbell aperture (2 MiB)
    IOBufferMemoryDescriptor *sysBuf{nullptr}; // debug: physically contiguous system memory for GPU VM experiments
    uint64_t fbAperPhys{0}, fbAperLen{0};
    // MMIO dword to write 0 to for an HDP flush (0 if the NBIO remap register was implausible).
    uint32_t hdpFlushDword{0};
    // PSP KM ring (debug selector 101): MC address once created, else 0. The GPCOM command + fence buffers
    // (selector 103) live just above the ring in VRAM; offsets are VRAM byte offsets, Mc the matching MC address.
    uint64_t ringMc{0}, ringOff{0};
    uint64_t cmdOff{0}, cmdMc{0}, fenceOff{0}, fenceMc{0};
    uint32_t fenceCounter{0};
    // Firmware bring-up regions (set when the ring is created): TMR the PSP copies firmware into, and fw_buf
    // where the CPU stages ucode for LOAD_IP_FW. Offsets are VRAM byte offsets, Mc the matching MC addresses.
    uint64_t tmrOff{0}, tmrMc{0}, tmrSize{0};
    uint64_t fwBufOff{0}, fwBufMc{0}, fwBufSize{0};
    bool tmrSetUp{false};
    // E8 state: the adopted queues (ring/wb/fence are VRAM byte offsets reached through BAR0) and the VMID 8
    // page-table pool (physically contiguous system memory; page 0 is the root). Sequence numbers are global across
    // the queues; each queue's fence holds the last sequence it finished, and fseq/fend keep its outstanding
    // submissions in order (sequence, ring position after it).
    struct GpuQueue {
        bool ready, gfx;
        uint32_t ringOff, ringDw, wbOff, fenceOff;
        uint64_t dbByte, wptr, doneEnd;
        uint64_t fseq[64], fend[64];
        uint32_t fvmid[64];                     // the hardware VMID each outstanding submission runs under
        volatile uint32_t head, tail;
        uint64_t lastDone, lastProgress;        // the hang watchdog's view: fence seen last, and when it last moved
        mutable uint64_t validFence;            // the last fence value queueFence accepted (gpuLock held)
        uint64_t killedSeq; bool killedAll;
        // Adopted before the last sleep froze the queues and not adopted again since: its ring, fence and wptr
        // belong to the GPU as it was before the power cycle. Submissions stay held until no queue is stale.
        bool stale;
    };
    GpuQueue gq[2]{};
    uint64_t gSeq{0};
    bool gpuReadyLocked() const { return gq[0].ready || gq[1].ready; }
    uint64_t gpuRetiredLocked() const;
    uint64_t queueFence(const GpuQueue &q, uint32_t reader) const;
    IOLock *gpuLock{nullptr};
    // RLC safe mode is one state for the whole GFX block: the hang watchdog (killWaves) and the PM tick (gfxoffPolicy,
    // cgPolicy) run on separate thread calls, so entering and leaving it is serialized.
    IOLock *rlcLock{nullptr};
    // One GPUVM context (page tables) per client, and the eight hardware VMIDs lent to contexts at submission time,
    // as amdgpu does: a fixed VMID per client capped Metal at eight processes, and with every app allowed Metal the
    // ninth got no device (2026-10-20). A context's handle is its index + 1.
    // A context's page tables, in physically contiguous 64 KiB chunks allocated as it maps (most contexts need one or
    // two): a single 4 MiB contiguous pool per context failed once memory was fragmented. Table i is page i % 16 of
    // chunk i / 16; table 0 is the root.
    static constexpr uint32_t kPtChunkBytes = 64u << 10, kPtChunkPages = kPtChunkBytes / 4096, kPtChunks = 256;
    struct VmCtx {
        IOBufferMemoryDescriptor *chunk[kPtChunks];
        uint64_t chunkPhys[kPtChunks];
        uint64_t phys;                    // the root table
        uint32_t pages, used;
        bool busy, quarantined;          // reserve tables and hardware VMID until verified reclamation
        bool tlbDirty;                   // MAP changed PTEs without an acknowledged invalidation (gpuLock held)
        uint32_t hw;                      // the hardware VMID pointed at these tables, 0 = none
        PhxHeldMemory held;
    };
    static constexpr uint32_t kMaxCtx = 96;
    VmCtx vm[kMaxCtx]{};
    struct HwVmid {
        uint32_t ctx;                     // handle of the context it points at, 0 = free
        uint64_t lastSeq, lastUse;        // its newest submission; when it was last bound or used
    };
    HwVmid hwv[8]{};
    uint64_t hwTick{0};
    uint32_t vmBind(uint32_t handle);
    VmCtx *vmCtx(uint32_t handle) { return handle && handle <= kMaxCtx && vm[handle - 1].busy && !vm[handle - 1].quarantined && !vm[handle - 1].held.active ? &vm[handle - 1] : nullptr; }
    bool hasQuarantinedVm() const;
    bool clearVmLocked(VmCtx &c);
    bool reapQuarantined(bool preparingSleep = false);
    uint64_t *ptTable(const VmCtx &c, uint64_t phys) const;
    uint64_t ptTablePhys(VmCtx &c, uint32_t i);
    // B-54: the entries the walker reads for va in context `handle` (PDB2, PDB1, PDB0, PTE); returns how many were
    // read, | 0x100 when the last entry is valid and points into page-table memory. Takes gpuLock; read-only.
    uint32_t vmWalk(uint32_t handle, uint64_t va, uint64_t out[4]);
    uint64_t *vmPte(VmCtx &c, uint64_t va, bool alloc);
    bool vmFlushTlb(uint32_t vmid);
    void ringPut(GpuQueue &q, uint32_t idx, uint32_t value);
    thread_call_t hangCall{nullptr};
    volatile bool hangStop{false};
    static void hangTick(thread_call_param_t self, thread_call_param_t);
    void hangCheck();
    void killWaves(uint32_t vmid, bool all);
    // SMU 13.0.4 power management (debug.phx_pm_*): metrics telemetry and the GFX clock policy, on their own timer
    thread_call_t pmCall{nullptr};
    volatile bool pmStop{false}, pmResync{false};
    bool pmReady{false}, pmDead{false};
    uint16_t pciDeviceId{0};
    uint32_t pmFails{0}, pmResets{0}, pmTicks{0};
    int pmModeApplied{0}, pmCap{0};
    static void pmTick(thread_call_param_t self, thread_call_param_t);
    void pmStep();
    bool pmSetup();
    IOReturn pmTransfer(uint32_t tableId, void *out, uint32_t len);
    bool pmSend(uint32_t msg, uint32_t arg);
    bool pmSetRange(int lo, int hi);
    void pmPolicy(const phx_smu13_0_4_metrics &m);
    // GFXOFF (debug.phx_pm_gfxoff): gfxAwake/gfxRelease bracket every GC register access; GfxGuard does it per scope
    mutable IOLock *gfxLock{nullptr};
    mutable int gfxRef{0};
    mutable bool gfxOffAllowed{false};
    mutable uint64_t gfxLastUse{0};
    bool gfxPgOn{false};
    bool cgOn{false}, cgSaved{false};
    uint32_t cgOld[6]{};
    uint32_t cgChecks{0};
    void cgPolicy();
    void gfxAwake() const;
    void gfxRelease() const;
    void gfxoffPolicy();
    void rlcSafeMode(bool enter) const;
    struct GfxGuard {
        const PhxBringup *p;
        explicit GfxGuard(const PhxBringup *q) : p(q) { p->gfxAwake(); }
        ~GfxGuard() { p->gfxRelease(); }
    };
    bool debug{false};
    bool smuUsed{false};
    volatile SInt32 sessionOpen{0};
};

OSDefineMetaClassAndStructors(PhxBringup, IOService)

class IOAccelPhxNativeClient : public IOUserClient {
    OSDeclareDefaultStructors(IOAccelPhxNativeClient)
public:
    bool initWithTask(task_t owningTask, void *securityID, UInt32 type) override;
    bool start(IOService *provider) override;
    IOReturn clientClose() override;
    void free() override;
    IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args, IOExternalMethodDispatch *dispatch,
                            OSObject *target, void *reference) override;
    IOReturn clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) override;
    // GPUVM fault report: which of this client's mappings holds `va` (48-bit), or the nearest ones around it
    // rec (flight record): [0] pid, [1] last submission, [2] state | handle << 8 | deadSeq << 24 with state 1 live
    // mapping, 2 dropped (held, B-49), 3 mapping of a freed BO, 4 unmapped, 5 mappings busy
    void faultDescribe(uint64_t va, char *out, size_t n, uint64_t rec[3]);
    uint32_t ctxHandle() const { return vmid; }

private:
    int pid{0};
    char pname[32]{};
    using Bo = PhxBo;
    struct Map {
        bool used;
        uint32_t handle;
        uint64_t va, size, off;
        uint32_t flags;
        // B-49: dropped (GEM_VA unmap or BO free) while the client's work may still use it. The page table entries
        // stay until the GPU retires deadSeq, as amdgpu orders an unmap after the BO's fences; `handle` may name a
        // newer BO by then, so a dead mapping is only ever matched by its VA range.
        bool dead;
        uint64_t deadSeq;
    };

    IOReturn doHello(IOExternalMethodArguments *a);
    IOReturn doQueryInfo(IOExternalMethodArguments *a);
    IOReturn doTopology(IOExternalMethodArguments *a);
    IOReturn doReadRegs(IOExternalMethodArguments *a);
    IOReturn doBoCreate(IOExternalMethodArguments *a);
    IOReturn doBoFree(IOExternalMethodArguments *a);
    IOReturn doBoImportHost(IOExternalMethodArguments *a);
    void boRelease(Bo &b, uint32_t handle);
    bool boUnmapAll(uint32_t h);
    void reapZombies(bool all);
    bool reapDeadMaps(uint64_t done);
    bool waitRetired(uint64_t seq);
    void dropDeadCount();
    uint32_t nDead{0};
    // A BO freed while the GPU may still run this client's work: its memory is held until the GPU retires lastSeq,
    // as amdgpu keeps a BO until its fences signal. Releasing it at once let the GPU (and its L2's write-backs) land in
    // pages the kernel had already handed to someone else.
    using Zombie = PhxZombie;
    static constexpr uint32_t kMaxZombies = kPhxMaxZombies;
    Zombie *zombies{nullptr};
    uint32_t nZombies{0};
    IOReturn doGemVa(IOExternalMethodArguments *a);
    IOReturn doCtx(IOExternalMethodArguments *a);
    IOReturn doSubmit(IOExternalMethodArguments *a);
    IOReturn doWaitSeq(IOExternalMethodArguments *a);
    IOReturn doSurfGpuMark(IOExternalMethodArguments *a);
    IOReturn doDbgSmu(IOExternalMethodArguments *a);
    IOReturn doDbgPspRing(IOExternalMethodArguments *a);
    IOReturn doDbgVramRead(IOExternalMethodArguments *a);
    IOReturn doDbgPspSubmit(IOExternalMethodArguments *a);
    IOReturn doDbgFwStage(IOExternalMethodArguments *a);
    IOReturn doDbgLoadIpFw(IOExternalMethodArguments *a);
    IOReturn doDbgPspCtl(IOExternalMethodArguments *a);
    IOReturn doDbgPspRaw(IOExternalMethodArguments *a);
    IOReturn doDbgWriteReg(IOExternalMethodArguments *a);
    IOReturn doDbgVramWrite(IOExternalMethodArguments *a);
    IOReturn doDbgDoorbell(IOExternalMethodArguments *a);
    IOReturn doDbgSysMem(IOExternalMethodArguments *a);
    IOReturn doDbgAdoptQueue(IOExternalMethodArguments *a);
    IOReturn doDbgClaim(IOExternalMethodArguments *a);
    void flushBos();
    Bo *findBo(uint32_t h);
    bool ibCovered(uint64_t vaCanon, uint64_t bytes);
    void freeAll();
    void closeVm();

    PhxBringup *owner{nullptr};
    IOLock *lock{nullptr};
    bool privileged{false};
    bool hello{false};
    bool closing{false}, quarantined{false};
    bool sessionClaimed{false};
    uint32_t vmid{0};        // this client's GPUVM context, taken on its first GPU mapping or submission
    uint64_t lastSeq{0};     // its newest submission: the context is released only once the GPU is past it
    bool ensureVmid() { return vmid || (vmid = owner->vmidAlloc()) != 0; }
    Bo *bos{nullptr};      // PHXN_MAX_BOS entries, index = handle
    Map *maps{nullptr};    // kMaxMaps entries
    bool ctx[PHXN_MAX_CTX + 1]{};
    uint64_t visUsed{0}, hiUsed{0}, gttUsed{0}, hostUsed{0};
    task_t task{nullptr};
    uint64_t emitted{0};
    uint32_t pendFenceHandle{0}, pendFenceOffset{0};
    uint64_t pendFenceSeq{0};
};

OSDefineMetaClassAndStructors(IOAccelPhxNativeClient, IOUserClient)

// ---- flight recorder -------------------------------------------------------------------------------------------
// Hard hangs and CPU-shutdown resets on these machines leave no panic report and no log: the disk is not written once
// a core is stuck. The UMA carve-out is DRAM the kernel never touches, and DRAM keeps its contents over a warm reset,
// so 1 MiB of it at carve-out offset kFltOff (nothing else lives there: the frame buffer, SMU table, TMR, GART table,
// rings and firmware buffer all sit below 80 MiB) holds a record that survives the reset:
//  - one slot per CPU: the register an MMIO access or the SMU message a transaction is on right now. A core that hangs
//    inside an access leaves its slot set, with the register and the time it started.
//  - a heartbeat from the 500 ms tick, and a ring of events (submissions, client open/close, VMID binds, hangs, wave
//    kills, GPUVM faults, power state changes, queue adoptions, SMU messages).
// It is written through an uncached mapping of the physical address (not BAR0), so it lands in DRAM at once and does
// not depend on the GPU. At the next boot the old record is decoded into debug.phx_flight_prev before it is reset.
static constexpr uint64_t kFltOff = 0x0F000000ull, kFltSize = 0x100000ull, kFltMagic = 0x31544c4636315852ull; // "RX16FLT1"
static constexpr uint32_t kFltSlots = 64, kFltEvts = 4096;
struct FltHdr { uint64_t magic; uint32_t version, bootSeq; uint64_t bootWallSec; uint64_t hbNs, hbCount, evIdx; };
struct FltSlot { uint32_t what, state; uint64_t startNs, count, thread; };   // state: 0 idle, 1 rreg, 2 wreg, 3 smu, 4 BAR0 read, 5 BAR0 write, 6 BAR2 doorbell
struct FltEvt { uint64_t ns; uint16_t cpu, type; uint32_t a; uint64_t b, c; };
static_assert(sizeof(FltSlot) == 32 && sizeof(FltEvt) == 32, "flight record layout");
static volatile uint8_t *gFlt;
static IOMemoryMap *gFltMap;
static char gFltPrev[8192];
// Preserve the entire previous boot before clearing its UMA record. Immutable until reboot.
static uint8_t *gFltPrevRaw;
static int sysctlFlightRaw SYSCTL_HANDLER_ARGS {
    return gFltPrevRaw ? SYSCTL_OUT(req, gFltPrevRaw, kFltSize) : ENOENT;
}
SYSCTL_PROC(_debug, OID_AUTO, phx_flight_prev_raw, CTLTYPE_OPAQUE | CTLFLAG_RD | CTLFLAG_LOCKED,
            nullptr, 0, sysctlFlightRaw, "S", "complete previous flight record, 1 MiB");
#include "flight_safety.h"
static volatile unsigned gFltSlotLocks[kFltSlots], gFltEventLocks[kFltEvts];
static volatile SInt64 gFltSlotDrops, gFltEventDrops;
SYSCTL_STRING(_debug, OID_AUTO, phx_flight_prev, CTLFLAG_RD | CTLFLAG_LOCKED, gFltPrev, sizeof(gFltPrev),
              "the flight record of the previous boot: heartbeat, MMIO/SMU accesses in progress, last events");
static bool gFltSysctlUp = false;
extern "C" int cpu_number(void);
static inline volatile FltHdr *fltHdr() { return reinterpret_cast<volatile FltHdr *>(gFlt); }
static inline volatile FltSlot *fltSlot(unsigned i) { return reinterpret_cast<volatile FltSlot *>(gFlt + 0x100) + i; }
static inline volatile FltEvt *fltEvtAt(uint64_t i) { return reinterpret_cast<volatile FltEvt *>(gFlt + 0x900) + (i % kFltEvts); }
static inline uint64_t fltNs() { uint64_t ns; absolutetime_to_nanoseconds(mach_absolute_time(), &ns); return ns; }
static inline unsigned fltBegin(uint32_t what, uint32_t state) {
    if (!gFlt)
        return kFltSlots;
    const unsigned c = static_cast<unsigned>(cpu_number()) % kFltSlots;
    if (!flight_safety::claim(&gFltSlotLocks[c])) {
        OSIncrementAtomic64(&gFltSlotDrops);
        return kFltSlots;
    }
    volatile FltSlot *s = fltSlot(c);
    s->what = what;
    s->startNs = fltNs();
    s->thread = reinterpret_cast<uint64_t>(current_thread());
    flight_safety::barrier();
    s->state = state;
    return c;
}
static inline void fltEnd(unsigned c) {
    if (c >= kFltSlots || !gFlt)
        return;
    volatile FltSlot *s = fltSlot(c);
    s->state = 0;
    s->count = s->count + 1;
    flight_safety::barrier();
    flight_safety::release(&gFltSlotLocks[c]);
}
enum { kFltEvClientOpen = 1, kFltEvClientClose, kFltEvSubmit, kFltEvKill, kFltEvVmFault, kFltEvPower, kFltEvAdopt,
       kFltEvSmu, kFltEvBind, kFltEvHang };
// B-54 fence_reject: a = queue (0 compute, 1 gfx) | reader << 8, b = the value read, c = the value kept. The first
// kFenceRejectEvents of each queue in a boot are recorded; re-adoption does not renew them.
static constexpr uint16_t kFltEvFenceReject = kFltEvHang + 10;
enum FenceReader : uint32_t { kFenceSubmit = 0, kFenceRetire = 1, kFenceHangCheck = 2 };
static constexpr uint32_t kFenceRejectEvents = 4;
static uint32_t gFenceRejectLogged[2];   // gpuLock held
static void fltEvent(uint16_t type, uint32_t a, uint64_t b, uint64_t c) {
    if (!gFlt)
        return;
    volatile FltHdr *h = fltHdr();
    const uint64_t i = static_cast<uint64_t>(OSIncrementAtomic64(reinterpret_cast<volatile SInt64 *>(&h->evIdx)));
    if (!flight_safety::claim(&gFltEventLocks[i % kFltEvts])) {
        OSIncrementAtomic64(&gFltEventDrops);
        return;
    }
    auto commit = reinterpret_cast<volatile unsigned long long *>(gFlt + 0x70000) + (i % kFltEvts);
    flight_safety::invalidate(commit);
    volatile FltEvt *e = fltEvtAt(i);
    e->ns = fltNs();
    e->cpu = static_cast<uint16_t>(cpu_number());
    e->type = type;
    e->a = a;
    e->b = b;
    e->c = c;
    flight_safety::publish(commit, i);
    flight_safety::release(&gFltEventLocks[i % kFltEvts]);
}
// GPU progress (b62), at +0xC0 after the meta words: when the hang tick last read it (under gpuLock, every 500 ms), the
// newest sequence handed to the GPU, each queue's completed fence and a count of updates. Submit events carry the
// queue's completed fence too (c = fence << 1 | gfx). Together they show whether the GPU was still completing work
// when a record stops; a submit event alone only says work was handed over. meta[6] = kFltProgressMagic marks both.
static constexpr uint64_t kFltProgressMagic = 0x474f525036325850ull;   // "PX62PROG"
static void fltProgress(unsigned queue, uint64_t done, uint64_t emitted) {
    if (!gFlt)
        return;
    auto p = reinterpret_cast<volatile uint64_t *>(gFlt + 0xC0);
    p[0] = fltNs();
    p[1] = emitted;
    p[2 + (queue & 1)] = done;
    p[4] = p[4] + 1;
}
static void fltHeartbeat() {
    if (!gFlt)
        return;
    volatile FltHdr *h = fltHdr();
    h->hbNs = fltNs();
    h->hbCount = h->hbCount + 1;
    auto meta = reinterpret_cast<volatile uint64_t *>(gFlt + 0x80);
    meta[2] = static_cast<uint64_t>(gFltSlotDrops);
    meta[3] = static_cast<uint64_t>(gFltEventDrops);
}

// Decode the previous boot's record (if any) into gFltPrev, then start a fresh one.
static void fltInit(uint64_t carvePhys) {
    if (gFlt || !carvePhys)
        return;
    IOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(carvePhys + kFltOff, kFltSize, kIODirectionInOut);
    IOMemoryMap *mm = md ? md->map(kIOMapInhibitCache) : nullptr;
    if (md)
        md->release();
    if (!mm)
        return;
    volatile uint8_t *p = reinterpret_cast<volatile uint8_t *>(mm->getVirtualAddress());
    gFltPrevRaw = static_cast<uint8_t *>(IOMalloc(kFltSize));
    if (!gFltPrevRaw) {
        IOLog("PhxBringup: cannot preserve previous flight record; leaving UMA evidence intact\n");
        mm->release();
        return;
    }
    for (size_t i = 0; i < kFltSize; i += 8)
        *reinterpret_cast<uint64_t *>(gFltPrevRaw + i) = *reinterpret_cast<volatile uint64_t *>(p + i);
    const volatile FltHdr *oh = reinterpret_cast<const volatile FltHdr *>(p);
    size_t o = 0;
#define FPUT(...) do { if (o < sizeof(gFltPrev)) \
        o += static_cast<size_t>(snprintf(gFltPrev + o, sizeof(gFltPrev) - o, __VA_ARGS__)); } while (0)
    uint32_t prevSeq = 0;
    if (oh->magic == kFltMagic && (oh->version == 1 || oh->version == 2)) {
        prevSeq = oh->bootSeq;
        const uint64_t hb = oh->hbNs, n = oh->evIdx;
        FPUT("boot #%u (wall %llu): last heartbeat at +%llu.%03llus (%llu beats), %llu events\n", oh->bootSeq,
             static_cast<unsigned long long>(oh->bootWallSec), static_cast<unsigned long long>(hb / 1000000000ull),
             static_cast<unsigned long long>(hb / 1000000ull % 1000), static_cast<unsigned long long>(oh->hbCount),
             static_cast<unsigned long long>(n));
        static const char *const kState[] = {"idle", "rreg", "wreg", "smu", "BAR0 read", "BAR0 write", "BAR2 doorbell"};
        for (unsigned c = 0; c < kFltSlots; c++) {
            const volatile FltSlot *s = reinterpret_cast<const volatile FltSlot *>(p + 0x100) + c;
            if (s->state && s->state <= 6)
                FPUT("IN PROGRESS cpu %u: %s 0x%x since +%llu.%03llus (thread 0x%llx, %llu done before)\n", c,
                     kState[s->state], s->what, static_cast<unsigned long long>(s->startNs / 1000000000ull),
                     static_cast<unsigned long long>(s->startNs / 1000000ull % 1000),
                     static_cast<unsigned long long>(s->thread), static_cast<unsigned long long>(s->count));
        }
        static const char *const kType[] = {"?", "open", "close", "submit", "kill", "vmfault", "power", "adopt", "smu",
                                            "bind", "hang", "wdt", "cc6", "KTEXT", "DMA_STOP", "CTX_HOLD", "CTX_RECLAIM"};
        if (oh->version == 2) {
            const auto meta = reinterpret_cast<const volatile uint64_t *>(p + 0x80);
            FPUT("v2 anchor: init_ns %llu epoch_us %llu; skipped nested slots %llu, busy event slots %llu\n",
                 meta[0], meta[1], meta[2], meta[3]);
        } else FPUT("v1: slots may be overwritten by nested calls; events have no commit markers\n");
        const uint64_t first = n > 40 ? n - 40 : 0;
        for (uint64_t i = first; i < n; i++) {
            if (oh->version == 2 && reinterpret_cast<const volatile uint64_t *>(p + 0x70000)[i % kFltEvts] != i + 1) {
                FPUT("event %llu incomplete or overwritten\n", i); continue;
            }
            const volatile FltEvt *e = reinterpret_cast<const volatile FltEvt *>(p + 0x900) + (i % kFltEvts);
            FPUT("+%llu.%03llus cpu%u %s a=0x%x b=0x%llx c=0x%llx\n", static_cast<unsigned long long>(e->ns / 1000000000ull),
                 static_cast<unsigned long long>(e->ns / 1000000ull % 1000), e->cpu,
                 e->type < sizeof(kType) / sizeof(kType[0]) ? kType[e->type] : "?", e->a, static_cast<unsigned long long>(e->b),
                 static_cast<unsigned long long>(e->c));
        }
        // the hang watchdog (+0x60 last user-space alive, +0x68 state)
        const volatile uint64_t *wh = reinterpret_cast<const volatile uint64_t *>(p + 0x60);
        if (wh[1] || wh[0])
            FPUT("watchdog: state %llu (1 armed and fed, 2 user space silent: let it fire); last user-space alive at +%llu.%03llus\n",
                 static_cast<unsigned long long>(wh[1]), static_cast<unsigned long long>(wh[0] / 1000000000ull),
                 static_cast<unsigned long long>(wh[0] / 1000000ull % 1000));
        // PhxAccel's part (src/phxaccel/accel/phxflight.h): heartbeat at +0x40, 64 slots at +0x40000, 2048 events at +0x50000
        const volatile uint64_t *ah = reinterpret_cast<const volatile uint64_t *>(p + 0x40);
        FPUT("PhxAccel: last heartbeat (vbl) at +%llu.%03llus (%llu beats), %llu events\n",
             static_cast<unsigned long long>(ah[0] / 1000000000ull), static_cast<unsigned long long>(ah[0] / 1000000ull % 1000),
             static_cast<unsigned long long>(ah[1]), static_cast<unsigned long long>(ah[2]));
        for (unsigned c = 0; c < kFltSlots; c++) {
            const volatile FltSlot *s = reinterpret_cast<const volatile FltSlot *>(p + 0x40000) + c;
            if (s->state == 4) {
                const uint32_t w = s->what & ~0xffu;
                FPUT("IN PROGRESS apic %u: PhxAccel %s (0x%x) since +%llu.%03llus (thread 0x%llx, %llu done before)\n", c,
                     w == 0x100 ? "vbl tick" : w == 0x200 ? "display transaction (phase in low byte)" : w == 0x300 ? "backlight MMIO" :
                     w == 0x400 ? "refresh MMIO" : "?", s->what, static_cast<unsigned long long>(s->startNs / 1000000000ull),
                     static_cast<unsigned long long>(s->startNs / 1000000ull % 1000),
                     static_cast<unsigned long long>(s->thread), static_cast<unsigned long long>(s->count));
            }
        }
        static const char *const kAType[] = {"?", "power", "fbevent", "iopfail", "resume", "alias"};
        const uint64_t an = ah[2], afirst = an > 12 ? an - 12 : 0;
        for (uint64_t i = afirst; i < an; i++) {
            if (oh->version == 2 && reinterpret_cast<const volatile uint64_t *>(p + 0x80000)[i % 2048] != i + 1) {
                FPUT("accel event %llu incomplete or overwritten\n", i); continue;
            }
            const volatile FltEvt *e = reinterpret_cast<const volatile FltEvt *>(p + 0x50000) + (i % 2048);
            FPUT("+%llu.%03llus apic%u accel %s a=0x%x b=0x%llx\n", static_cast<unsigned long long>(e->ns / 1000000000ull),
                 static_cast<unsigned long long>(e->ns / 1000000ull % 1000), e->cpu, e->type <= 5 ? kAType[e->type] : "?", e->a,
                 static_cast<unsigned long long>(e->b));
        }
    } else {
        FPUT("no flight record from the previous boot (magic 0x%llx)\n", static_cast<unsigned long long>(oh->magic));
    }
#undef FPUT
    for (size_t i = 0; i < kFltSize; i += 8)   // both writers, metadata and commit arrays
        *reinterpret_cast<volatile uint64_t *>(p + i) = 0;
    volatile FltHdr *h = reinterpret_cast<volatile FltHdr *>(p);
    clock_sec_t secs; clock_usec_t usecs;
    clock_get_calendar_microtime(&secs, &usecs);
    h->version = 2;
    h->bootSeq = prevSeq + 1;
    h->bootWallSec = secs;
    auto meta = reinterpret_cast<volatile uint64_t *>(p + 0x80);
    meta[0] = fltNs();
    meta[1] = static_cast<uint64_t>(secs) * 1000000 + usecs;
    meta[6] = kFltProgressMagic;
    h->magic = kFltMagic;
    gFltMap = mm;
    gFlt = p;
    if (!gFltSysctlUp) {
        sysctl_register_oid(&sysctl__debug_phx_flight_prev);
        sysctl_register_oid(&sysctl__debug_phx_flight_prev_raw);
        gFltSysctlUp = true;
    }
    IOLog("PhxBringup: flight record at carve-out +0x%llx; previous: %.200s\n", static_cast<unsigned long long>(kFltOff), gFltPrev);
}

// ---- core C6 / package C6 (debug.phx_cc6, debug.phx_cstate) ---------------------------------------------------
// Several panics here share one signature: a core woken from idle (processor_idle, LAPIC timer vector 0xDD) faults on
// an instruction that cannot fault, and half the cores no longer answer an NMI. That is the shape of a core that came
// back from CC6 broken. Family 19h: MSR C001_0296 CStateCfg, CCR0/1/2_CC6EN = bits 6, 14, 22; MSR C001_0292 PMGT_MISC,
// PC6En = bit 32 (the bits ZenStates clears for "disable C6"). Read only on demand, never at boot.
// debug.phx_cc6: 1 = as the firmware set it, 0 = core and package C6 off on every CPU (back to the saved values on 1).
extern "C" void mp_rendezvous_no_intrs(void (*action)(void *), void *arg);
static constexpr uint32_t kMsrCStateCfg = 0xC0010296u, kMsrPmgtMisc = 0xC0010292u;
static constexpr uint64_t kCc6Bits = (1ull << 6) | (1ull << 14) | (1ull << 22), kPc6Bit = 1ull << 32;
static inline uint64_t phxRdmsr(uint32_t m) {
    uint32_t lo, hi;
    __asm__ __volatile__("rdmsr" : "=a"(lo), "=d"(hi) : "c"(m));
    return (static_cast<uint64_t>(hi) << 32) | lo;
}
static inline void phxWrmsr(uint32_t m, uint64_t v) {
    __asm__ __volatile__("wrmsr" ::"c"(m), "a"(static_cast<uint32_t>(v)), "d"(static_cast<uint32_t>(v >> 32)));
}
struct CstSnap { uint64_t cfg[64], pmgt[64]; };
static CstSnap gCstSaved;
static bool gCstHaveSaved = false;
static int gCc6 = 1;
static void cstReadOne(void *arg) {
    CstSnap *s = static_cast<CstSnap *>(arg);
    const unsigned c = static_cast<unsigned>(cpu_number()) % 64;
    s->cfg[c] = phxRdmsr(kMsrCStateCfg);
    s->pmgt[c] = phxRdmsr(kMsrPmgtMisc);
}
static void cstWriteOne(void *arg) {
    const int on = *static_cast<int *>(arg);
    const unsigned c = static_cast<unsigned>(cpu_number()) % 64;
    uint64_t cfg = phxRdmsr(kMsrCStateCfg), pm = phxRdmsr(kMsrPmgtMisc);
    if (on) {
        cfg = (cfg & ~kCc6Bits) | (gCstSaved.cfg[c] & kCc6Bits);
        pm = (pm & ~kPc6Bit) | (gCstSaved.pmgt[c] & kPc6Bit);
    } else {
        cfg &= ~kCc6Bits;
        pm &= ~kPc6Bit;
    }
    phxWrmsr(kMsrCStateCfg, cfg);
    phxWrmsr(kMsrPmgtMisc, pm);
}
static int sysctlCstate SYSCTL_HANDLER_ARGS {
    static CstSnap s;
    bzero(&s, sizeof(s));
    mp_rendezvous_no_intrs(cstReadOne, &s);
    char buf[2048];
    size_t o = 0;
    unsigned n = 0, cc6 = 0, pc6 = 0;
    for (unsigned c = 0; c < 64; c++) {
        if (!s.cfg[c] && !s.pmgt[c]) continue;
        n++;
        if (s.cfg[c] & kCc6Bits) cc6++;
        if (s.pmgt[c] & kPc6Bit) pc6++;
    }
    o += static_cast<size_t>(snprintf(buf + o, sizeof(buf) - o, "%u cpus: CC6 on %u, PC6 on %u | cpu0 CStateCfg 0x%016llx PMGT_MISC 0x%016llx",
                                      n, cc6, pc6, static_cast<unsigned long long>(s.cfg[0]), static_cast<unsigned long long>(s.pmgt[0])));
    for (unsigned c = 1; c < 64 && o < sizeof(buf) - 64; c++)
        if ((s.cfg[c] || s.pmgt[c]) && (s.cfg[c] != s.cfg[0] || s.pmgt[c] != s.pmgt[0]))
            o += static_cast<size_t>(snprintf(buf + o, sizeof(buf) - o, " | cpu%u 0x%llx 0x%llx", c,
                                              static_cast<unsigned long long>(s.cfg[c]), static_cast<unsigned long long>(s.pmgt[c])));
    return sysctl_handle_string(oidp, buf, 0, req);
}
SYSCTL_PROC(_debug, OID_AUTO, phx_cstate, CTLTYPE_STRING | CTLFLAG_RD | CTLFLAG_LOCKED, nullptr, 0, sysctlCstate, "A",
            "core C6 / package C6 enables (MSR C001_0296, C001_0292), read on every CPU now");
static int sysctlCc6 SYSCTL_HANDLER_ARGS {
    int v = gCc6;
    const int err = sysctl_handle_int(oidp, &v, 0, req);
    if (err || !req->newptr) return err;
    v = v ? 1 : 0;
    if (v == gCc6) return 0;
    if (!gCstHaveSaved) {
        bzero(&gCstSaved, sizeof(gCstSaved));
        mp_rendezvous_no_intrs(cstReadOne, &gCstSaved);
        gCstHaveSaved = true;
    }
    mp_rendezvous_no_intrs(cstWriteOne, &v);
    gCc6 = v;
    fltEvent(kFltEvHang + 2, static_cast<uint32_t>(v), gCstSaved.cfg[0], gCstSaved.pmgt[0]);
    IOLog("PhxBringup: core/package C6 %s (saved CStateCfg 0x%llx PMGT_MISC 0x%llx)\n", v ? "back as the firmware set it" : "OFF",
          static_cast<unsigned long long>(gCstSaved.cfg[0]), static_cast<unsigned long long>(gCstSaved.pmgt[0]));
    return 0;
}
SYSCTL_PROC(_debug, OID_AUTO, phx_cc6, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, sysctlCc6, "I",
            "1 = core/package C6 as the firmware set it, 0 = off on every CPU");

// ---- kernel text guard (debug.phx_ktext_*) -------------------------------------------------------------------
// Compare the live x86 kernel text with a boot-time copy every two seconds. The
// same IOLog prologue occurs in images with different section lengths and offsets.
struct KernelTextLayout {
    const char *uuid;
    size_t ioLogOffset;  // within mach_kernel's __TEXT,__text
    size_t length;
};
static constexpr KernelTextLayout kKtLayouts[] = {
    {"39CC2C26-3F72-3565-89C4-94DFE36DFDF2", 0x79b9d0, 0x8ce1c0},  // 25G83
    {"28267FD5-3E1E-3686-8A1C-E73E2466FCFB", 0x79e570, 0x8d1190},  // 25G342
};
static constexpr uint64_t kKtText = 0xffffff8000202000ull;  // file VM address in both images
static const uint8_t *gKtLive;
static uint8_t *gKtCopy;
static size_t gKtLen;
static int gKtHits = 0, gKtOn = 0;
static char gKtLast[1024];
SYSCTL_INT(_debug, OID_AUTO, phx_ktext_hits, CTLFLAG_RD | CTLFLAG_LOCKED, &gKtHits, 0, "kernel __text pages found changed");
SYSCTL_INT(_debug, OID_AUTO, phx_ktext_on, CTLFLAG_RD | CTLFLAG_LOCKED, &gKtOn, 0, "1: the kernel text guard runs");
SYSCTL_STRING(_debug, OID_AUTO, phx_ktext_last, CTLFLAG_RD | CTLFLAG_LOCKED, gKtLast, sizeof(gKtLast), "the last changed kernel text pages");
static void ktextInit() {
    char uuid[37] = {};
    size_t size = sizeof(uuid);
    if (sysctlbyname("kern.uuid", uuid, &size, nullptr, 0) || size != sizeof(uuid) || uuid[size - 1]) {
        snprintf(gKtLast, sizeof(gKtLast), "off: kernel UUID unavailable");
        return;
    }
    const KernelTextLayout *layout = nullptr;
    for (const auto &candidate : kKtLayouts) {
        if (!strcmp(uuid, candidate.uuid)) {
            layout = &candidate;
            break;
        }
    }
    if (!layout) {
        snprintf(gKtLast, sizeof(gKtLast), "off: unsupported kernel UUID %s", uuid);
        return;
    }
    static const uint8_t kIOLogHead[24] = {0x55, 0x48, 0x89, 0xe5, 0x41, 0x56, 0x53, 0x48, 0x81, 0xec, 0x00, 0x02,
                                           0x00, 0x00, 0x48, 0x89, 0xfb, 0x48, 0x89, 0xb5, 0xf8, 0xfd, 0xff, 0xff};
    static const uint8_t kTextHead[16] = {0x55, 0x48, 0x89, 0xe5, 0x53, 0x41, 0x54, 0x41, 0x55, 0x41, 0x56, 0x41,
                                          0x57, 0x56, 0x51, 0x48};
    const uint8_t *iolog = reinterpret_cast<const uint8_t *>(&IOLog);
    const uint8_t *text = iolog - layout->ioLogOffset;
    if (memcmp(iolog, kIOLogHead, sizeof(kIOLogHead)) || memcmp(text, kTextHead, sizeof(kTextHead))) {
        snprintf(gKtLast, sizeof(gKtLast), "off: kernel text signature mismatch for %s", uuid);
        return;
    }
    gKtCopy = static_cast<uint8_t *>(IOMalloc(layout->length));
    if (!gKtCopy) {
        snprintf(gKtLast, sizeof(gKtLast), "off: cannot allocate kernel text snapshot");
        return;
    }
    gKtLive = text;
    gKtLen = layout->length;
    bcopy(gKtLive, gKtCopy, gKtLen);
    gKtLast[0] = 0;
    gKtHits = 0;
    gKtOn = 1;
    IOLog("PhxBringup: kernel text guard on (%zu KiB, kernel %s)\n", gKtLen >> 10, uuid);
}
static uint64_t ktextPhys(uint64_t va) {
    uint64_t pa = 0;
    if (IOMemoryDescriptor *md = IOMemoryDescriptor::withAddressRange(va & ~0xfffull, 4096, kIODirectionIn, kernel_task)) {
        if (md->prepare() == kIOReturnSuccess) {
            pa = md->getPhysicalSegment(0, nullptr, kIOMemoryMapperNone) + (va & 0xfff);
            md->complete();
        }
        md->release();
    }
    return pa;
}
static void ktextCheck() {
    if (!gKtOn)
        return;
    for (uint64_t o = 0; o < gKtLen; o += 4096) {
        const uint64_t n = gKtLen - o < 4096 ? gKtLen - o : 4096;
        if (!memcmp(gKtLive + o, gKtCopy + o, n))
            continue;
        uint64_t d = 0;
        while (d < n && gKtLive[o + d] == gKtCopy[o + d])
            d++;
        if (d == n)
            continue;
        uint64_t last = n - 1;
        while (last > d && gKtLive[o + last] == gKtCopy[o + last])
            last--;
        const uint64_t va = reinterpret_cast<uint64_t>(gKtLive + o + d), pa = ktextPhys(va);
        char oldb[3 * 16 + 1] = {0}, newb[3 * 16 + 1] = {0};
        for (unsigned i = 0; i < 16 && o + d + i < gKtLen; i++) {
            snprintf(oldb + 3 * i, 4, "%02x ", gKtCopy[o + d + i]);
            snprintf(newb + 3 * i, 4, "%02x ", gKtLive[o + d + i]);
        }
        gKtHits++;
        fltEvent(kFltEvHang + 3, static_cast<uint32_t>(o + d), pa, *reinterpret_cast<const uint64_t *>(gKtLive + o + (d & ~7ull)));
        IOLog("PhxBringup: KERNEL TEXT CHANGED at unslid 0x%llx (phys 0x%llx), %llu bytes span: was %s now %s\n",
              static_cast<unsigned long long>(kKtText + o + d), static_cast<unsigned long long>(pa),
              static_cast<unsigned long long>(last - d + 1), oldb, newb);
        const size_t used = strlen(gKtLast);
        if (used > sizeof(gKtLast) - 200) gKtLast[0] = 0;
        const size_t u2 = strlen(gKtLast);
        snprintf(gKtLast + u2, sizeof(gKtLast) - u2, "#%d +%llus unslid 0x%llx phys 0x%llx span %llu was %snow %s| ", gKtHits,
                 static_cast<unsigned long long>(fltNs() / 1000000000ull), static_cast<unsigned long long>(kKtText + o + d),
                 static_cast<unsigned long long>(pa), static_cast<unsigned long long>(last - d + 1), oldb, newb);
        bcopy(gKtLive + o, gKtCopy + o, n);   // report each change once
    }
}

// ---- hang watchdog (FCH WDT) -----------------------------------------------------------------------------------
// Most hangs end with the power button held, a cold power-off in which DRAM, and the flight record with it, fades. The
// FCH watchdog (AMD's TCO, Linux sp5100_tco in its EFCH MMIO layout) resets the machine warm when it is not fed: DRAM
// survives, and the reset reason reads "watchdog". It is fed from the 500 ms tick only while user space is alive too
// (the black box writes debug.phx_alive every second), so a stuck kernel (no tick) and a stuck user space (no alive)
// both end in a warm reset: after kWdtCount s for the first, after kAliveGrace + kWdtCount s for the second.
// Off until debug.phx_wdt_enable=1 and a first alive; stopped over a system sleep and at shutdown; debug.phx_alive=0
// (the black box on its way out) stops it too. -phxnowdt keeps it off. debug.phx_wdt_info: what the probe read.
//  PM registers (ACPI MMIO 0xFED80300): 0x00 DECODEEN (bit 7 WDT_TMREN: decode at 0xFEB00000 and run), 0x03 DECODEEN3
//  (bits 1:0 second resolution, bits 3:2 watchdog disable), 0x04 ISACONTROL (bit 1: alternate decode at 0xFED80B00).
//  WDT: +0 CONTROL (0 run, 1 fired, 2 power off instead of reset, 3 disabled by hardware, 7 trigger), +4 COUNT (s).
static constexpr uint32_t kWdtCount = 30;
static constexpr uint64_t kAliveGraceNs = 40ull * 1000000000ull;
static int gWdtEnable = 0, gWdtState = 0;   // state: 0 off, 1 armed and fed, 2 user space silent: let it fire
static volatile uint64_t gAliveNs = 0;
static volatile bool gAliveStop = false, gWdtSuspended = false;
static volatile uint8_t *gFchPage, *gWdtBase;
static IOMemoryMap *gFchMap, *gWdtMap;
static IOLock *gWdtLock;
static char gWdtInfo[256];
SYSCTL_INT(_debug, OID_AUTO, phx_wdt_enable, CTLFLAG_RW | CTLFLAG_LOCKED, &gWdtEnable, 0,
           "1: arm the FCH watchdog once user space is alive (a hang then ends in a warm reset that keeps the flight record)");
SYSCTL_INT(_debug, OID_AUTO, phx_wdt_state, CTLFLAG_RD | CTLFLAG_LOCKED, &gWdtState, 0,
           "0 off, 1 armed and fed, 2 user space silent: letting it fire");
SYSCTL_STRING(_debug, OID_AUTO, phx_wdt_info, CTLFLAG_RD | CTLFLAG_LOCKED, gWdtInfo, sizeof(gWdtInfo), "what the probe read");
static int sysctlAlive SYSCTL_HANDLER_ARGS {
    int v = 0;
    const int err = sysctl_handle_int(oidp, &v, 0, req);
    if (err || !req->newptr) return err;
    if (v) { gAliveNs = fltNs(); gAliveStop = false; }
    else gAliveStop = true;
    if (gFlt) *reinterpret_cast<volatile uint64_t *>(gFlt + 0x60) = gAliveNs;
    return 0;
}
SYSCTL_PROC(_debug, OID_AUTO, phx_alive, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, sysctlAlive, "I",
            "user space liveness for the watchdog: 1 every second, 0 to stop it");
static bool gWdtSysctlUp = false;

static inline uint8_t pm8(unsigned i) { return gFchPage[0x300 + i]; }
static inline void pm8w(unsigned i, uint8_t v) { gFchPage[0x300 + i] = v; }
static inline uint32_t wdt32(unsigned i) { return *reinterpret_cast<volatile uint32_t *>(gWdtBase + i); }
static inline void wdt32w(unsigned i, uint32_t v) { *reinterpret_cast<volatile uint32_t *>(gWdtBase + i) = v; }
static void wdtSetState(int s) {
    if (gWdtState != s) fltEvent(kFltEvHang + 1, static_cast<uint32_t>(s), 0, 0);
    gWdtState = s;
    if (gFlt) *reinterpret_cast<volatile uint64_t *>(gFlt + 0x68) = static_cast<uint64_t>(s);
}

// Read-only: find the watchdog's registers. Nothing is written until it is armed.
static void wdtProbe() {
    if (!gWdtSysctlUp) {
        sysctl_register_oid(&sysctl__debug_phx_wdt_enable);
        sysctl_register_oid(&sysctl__debug_phx_wdt_state);
        sysctl_register_oid(&sysctl__debug_phx_wdt_info);
        sysctl_register_oid(&sysctl__debug_phx_alive);
        sysctl_register_oid(&sysctl__debug_phx_cstate);
        sysctl_register_oid(&sysctl__debug_phx_cc6);
        sysctl_register_oid(&sysctl__debug_phx_ktext_hits);
        sysctl_register_oid(&sysctl__debug_phx_ktext_on);
        sysctl_register_oid(&sysctl__debug_phx_ktext_last);
        gWdtSysctlUp = true;
        ktextInit();
    }
    if (gFchMap) return;
    char flag;
    if (PE_parse_boot_argn("-phxnowdt", &flag, sizeof(flag))) { snprintf(gWdtInfo, sizeof(gWdtInfo), "off (-phxnowdt)"); return; }
    gWdtLock = IOLockAlloc();
    if (IOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(0xFED80000ull, 0x1000, kIODirectionInOut)) {
        gFchMap = md->map(kIOMapInhibitCache);
        md->release();
    }
    if (!gFchMap || !gWdtLock) { snprintf(gWdtInfo, sizeof(gWdtInfo), "no FCH ACPI MMIO mapping"); return; }
    gFchPage = reinterpret_cast<volatile uint8_t *>(gFchMap->getVirtualAddress());
    // Linux sp5100_tco (efch_mmio) does this at load: DECODEEN bit 7 (WDT_TMREN) enables the watchdog's register
    // decode and its timer; without it CONTROL reads "disabled". The firmware here leaves it clear. The timer's run
    // bit stays clear (stopped below if not), so nothing counts until it is armed.
    const uint8_t de0 = pm8(0);
    if (!(de0 & 0x80)) pm8w(0, static_cast<uint8_t>(de0 | 0x80));
    const uint8_t de = pm8(0), de3 = pm8(3), isa = pm8(4);
    uint32_t ctlA = 0xffffffffu, ctlB = 0xffffffffu, cntB = 0xffffffffu;
    IOMemoryMap *mA = nullptr;
    if (de & 0x80) {
        if (IOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(0xFEB00000ull, 0x1000, kIODirectionInOut)) {
            mA = md->map(kIOMapInhibitCache);
            md->release();
        }
        if (mA) ctlA = *reinterpret_cast<volatile uint32_t *>(mA->getVirtualAddress());
    }
    if (isa & 0x02) {
        ctlB = *reinterpret_cast<volatile uint32_t *>(gFchPage + 0xB00);
        cntB = *reinterpret_cast<volatile uint32_t *>(gFchPage + 0xB04);
    }
    const char *chosen = "none";
    if (ctlB != 0xffffffffu) { gWdtBase = gFchPage + 0xB00; chosen = "0xfed80b00"; if (mA) mA->release(); }
    else if (ctlA != 0xffffffffu && mA) { gWdtMap = mA; gWdtBase = reinterpret_cast<volatile uint8_t *>(mA->getVirtualAddress()); chosen = "0xfeb00000"; }
    else if (mA) mA->release();
    const uint32_t ctl = gWdtBase ? wdt32(0) : 0;
    if (gWdtBase && (ctl & 0x08)) gWdtBase = nullptr;   // disabled by the hardware: never touch it
    if (gWdtBase && (ctl & 0x01)) wdt32w(0, ctl & ~1u);  // left running by the firmware: stop it, as Linux does
    snprintf(gWdtInfo, sizeof(gWdtInfo),
             "pm decodeen 0x%02x->0x%02x decodeen3 0x%02x isacontrol 0x%02x | wdt@feb00000 ctl 0x%08x | wdt@fed80b00 ctl 0x%08x count %u | "
             "using %s%s%s%s", de0, de, de3, isa, ctlA, ctlB, cntB, gWdtBase ? chosen : "none", (ctl & 0x02) ? ", FIRED before this boot" : "",
             (ctl & 0x01) ? ", was running (stopped)" : "",
             (ctl & 0x08) ? ", DISABLED by hardware" : "");
    IOLog("PhxBringup: watchdog probe: %s\n", gWdtInfo);
}

static void wdtStopLocked(const char *why) {
    if (!gWdtBase || gWdtState == 0) return;
    wdt32w(0, wdt32(0) & ~1u);
    wdtSetState(0);
    IOLog("PhxBringup: watchdog stopped (%s)\n", why);
}
static void wdtStop(const char *why) {
    if (!gWdtLock) return;
    IOLockLock(gWdtLock);
    wdtStopLocked(why);
    IOLockUnlock(gWdtLock);
}

// From the 500 ms tick.
static void wdtTick() {
    if (!gWdtBase || !gWdtLock) return;
    IOLockLock(gWdtLock);
    const uint64_t now = fltNs();
    const bool alive = gAliveNs && now - gAliveNs < kAliveGraceNs && !gAliveStop;
    if (gWdtState == 0) {
        if (gWdtEnable && alive && !gWdtSuspended) {
            // Linux sp5100_tco: decode and timer on, second resolution, watchdog not disabled, action reset, count, start
            if (!(pm8(0) & 0x80)) pm8w(0, pm8(0) | 0x80);
            pm8w(3, static_cast<uint8_t>((pm8(3) & ~0x0Cu) | 0x03u));
            wdt32w(0, wdt32(0) & ~0x04u);
            wdt32w(4, kWdtCount);
            wdt32w(0, wdt32(0) & ~1u);
            wdt32w(0, wdt32(0) | 1u);
            wdt32w(0, wdt32(0) | 0x80u);   // a distinct write: trigger
            wdtSetState(1);
            IOLog("PhxBringup: watchdog armed: %u s, fed while user space is alive (grace %llu s)\n", kWdtCount,
                  static_cast<unsigned long long>(kAliveGraceNs / 1000000000ull));
        }
    } else if (!gWdtEnable || gAliveStop || gWdtSuspended) {
        wdtStopLocked(!gWdtEnable ? "disabled" : gAliveStop ? "user space said stop" : "sleep");
    } else if (alive) {
        wdt32w(0, wdt32(0) | 0x80u);   // feed
        if (gWdtState != 1) wdtSetState(1);
    } else if (gWdtState != 2) {
        wdtSetState(2);   // not fed any more: a warm reset in at most kWdtCount s
    }
    IOLockUnlock(gWdtLock);
}

// ---- GPUVM faults --------------------------------------------------------------------------------------------
// GCVM_L2_PROTECTION_FAULT_CNTL was left at 0x2 by the bring-up (a debug setting: no default-page redirect), so the
// first bad access of any client stopped the GPU for good: the queue hung, the wave kill could not move it, WindowServer
// timed out and the whole machine stopped (RX16, 2026-11-14 16:00 and 17:01: VMID 10 read / VMID 8 write faults).
// Linux sets 0x3ffffffc: every fault is redirected to a dummy page and the GPU goes on; the client gets wrong data, the
// machine survives. The default address the bring-up copied from the Linux trace (0xa23c, page 0x0A23C000) is a page
// of Linux's own, a random page under macOS, so the redirect target is a page allocated here. debug.phx_vm_fault_redirect
// (1) turns the redirect on at every bring-up; 0 keeps the stop-on-fault setting for debugging.
static constexpr uint32_t kRegFaultCntl = 0x2824, kRegFaultStatus = 0x2828, kRegFaultAddrLo = 0x2829,
                          kRegFaultAddrHi = 0x282a, kRegFaultDefLo = 0x282b, kRegFaultDefHi = 0x282c;
static int gVmFaultRedirect = 1, gVmFaults = 0;
static char gVmLastFault[512];
SYSCTL_INT(_debug, OID_AUTO, phx_vm_fault_redirect, CTLFLAG_RW | CTLFLAG_LOCKED, &gVmFaultRedirect, 0,
           "1: GPUVM faults go to a dummy page and the GPU goes on (Linux); 0: the GPU stops on a fault (applied at bring-up)");
SYSCTL_INT(_debug, OID_AUTO, phx_vm_faults, CTLFLAG_RD | CTLFLAG_LOCKED, &gVmFaults, 0, "GPUVM faults seen");
SYSCTL_STRING(_debug, OID_AUTO, phx_vm_last_fault, CTLFLAG_RD | CTLFLAG_LOCKED, gVmLastFault, sizeof(gVmLastFault),
              "the last GPUVM fault: status, VMID, address, and the process and mapping it belongs to");
static bool gVmSysctlUp = false;

// The open user clients, so that a fault's VMID can be traced back to its process and mappings.
static IOLock *gClientsLock;
static IOAccelPhxNativeClient *gClients[64];
static void phxClientRegister(IOAccelPhxNativeClient *c, bool add) {
    if (!gClientsLock)
        return;
    fltEvent(add ? kFltEvClientOpen : kFltEvClientClose, 0, reinterpret_cast<uint64_t>(c), 0);
    IOLockLock(gClientsLock);
    for (auto &slot : gClients) {
        if (add && !slot) { slot = c; break; }
        if (!add && slot == c) { slot = nullptr; break; }
    }
    IOLockUnlock(gClientsLock);
}
static void phxFaultOwner(uint32_t ctx, uint64_t va, char *out, size_t n, uint64_t rec[3]) {
    snprintf(out, n, "ctx %u: no open client", ctx);
    rec[0] = rec[1] = rec[2] = 0;
    if (!gClientsLock)
        return;
    IOLockLock(gClientsLock);
    for (IOAccelPhxNativeClient *c : gClients)
        if (c && c->ctxHandle() == ctx) {
            c->faultDescribe(va, out, n, rec);
            break;
        }
    IOLockUnlock(gClientsLock);
}

void IOAccelPhxNativeClient::faultDescribe(uint64_t va, char *out, size_t n, uint64_t rec[3]) {
    rec[0] = static_cast<uint64_t>(pid);
    rec[1] = lastSeq;
    rec[2] = 5;
    if (!lock || !maps || !IOLockTryLock(lock)) {
        snprintf(out, n, "pid %d %s (mappings busy)", pid, pname);
        return;
    }
    int in = -1, below = -1, above = -1;
    for (int i = 0; i < kMaxMaps; i++) {
        if (!maps[i].used)
            continue;
        const Map &m = maps[i];
        if (va >= m.va && va < m.va + m.size) { in = i; break; }
        if (m.va + m.size <= va && (below < 0 || m.va > maps[below].va)) below = i;
        if (m.va > va && (above < 0 || m.va < maps[above].va)) above = i;
    }
    if (in >= 0) {
        const Map &m = maps[in];
        const Bo *b = m.handle < PHXN_MAX_BOS && !m.dead ? &bos[m.handle] : nullptr;
        rec[2] = (m.dead ? 2u : b && b->md ? 1u : 3u) | static_cast<uint64_t>(m.handle & 0xffff) << 8 |
                 (m.deadSeq & 0xffffffffffull) << 24;
        snprintf(out, n, "pid %d %s: inside BO %u (va 0x%llx+0x%llx, off 0x%llx, map flags 0x%x, domain %u, bo %s, "
                 "held to seq %llu, last submit %llu)", pid,
                 pname, m.handle, static_cast<unsigned long long>(m.va), static_cast<unsigned long long>(m.size),
                 static_cast<unsigned long long>(m.off), m.flags, b && b->md ? b->domain : 0,
                 m.dead ? "DROPPED" : b && b->md ? "alive" : "FREED", static_cast<unsigned long long>(m.deadSeq),
                 static_cast<unsigned long long>(lastSeq));
    } else {
        rec[2] = 4;
        snprintf(out, n, "pid %d %s: UNMAPPED; below BO %u ends 0x%llx (%lld bytes before), above BO %u at 0x%llx", pid,
                 pname, below >= 0 ? maps[below].handle : 0,
                 below >= 0 ? static_cast<unsigned long long>(maps[below].va + maps[below].size) : 0ull,
                 below >= 0 ? static_cast<long long>(va - (maps[below].va + maps[below].size)) : -1ll,
                 above >= 0 ? maps[above].handle : 0, above >= 0 ? static_cast<unsigned long long>(maps[above].va) : 0ull);
    }
    IOLockUnlock(lock);
}

// ---- B-54 late-write trap (orch-115, roadmap step 2; phx_late_trap.h) ----------------------------------------------
static phxlate::Trap gLate;
static IOLock *gLateLock;
static volatile SInt64 gLateChecked, gLateSkipped, gLateHits, gLateHeld;
static char gLateLast[256];
SYSCTL_QUAD(_debug, OID_AUTO, phx_late_checked_pages, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gLateChecked,
            "pages of released driver-only buffers watched for late writes and found intact");
SYSCTL_QUAD(_debug, OID_AUTO, phx_late_skipped_pages, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gLateSkipped,
            "pages of released driver-only buffers released unwatched (trap full or too large)");
SYSCTL_QUAD(_debug, OID_AUTO, phx_late_hits, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gLateHits,
            "released buffers changed while watched (late writes); each is kept and GPU work is stopped");
SYSCTL_QUAD(_debug, OID_AUTO, phx_late_held_bytes, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gLateHeld,
            "bytes of released buffers held by the late-write trap now");
SYSCTL_STRING(_debug, OID_AUTO, phx_late_last, CTLFLAG_RD | CTLFLAG_LOCKED, gLateLast, sizeof(gLateLast),
              "the last late write: owner pid, size, age, first changed offset and value");
static void lateFlush(const void *p) { __asm__ __volatile__("clflush (%0)" ::"r"(p) : "memory"); }
static void lateCounters() {
    gLateChecked = static_cast<SInt64>(gLate.checkedPages);
    gLateSkipped = static_cast<SInt64>(gLate.skippedPages);
    gLateHits = static_cast<SInt64>(gLate.hits);
    gLateHeld = static_cast<SInt64>(gLate.bytes);
}
bool PhxBringup::lateTrapTake(IOMemoryDescriptor *md, uint8_t *kva, uint64_t size, int pid, uint32_t handle) {
    if (!gLateLock) {
        IOLock *l = IOLockAlloc();
        if (l && !OSCompareAndSwapPtr(nullptr, l, reinterpret_cast<void *volatile *>(&gLateLock)))
            IOLockFree(l);
        if (!gLateLock)
            return false;
    }
    IOLockLock(gLateLock);
    const bool held = phxlate::take(gLate, md, kva, size, pid, handle, fltNs(), lateFlush);
    __asm__ __volatile__("mfence" ::: "memory");
    lateCounters();
    IOLockUnlock(gLateLock);
    return held;
}
// From the 500 ms tick (force: at stop, release what is intact). A changed buffer is never released; GPU work stops at
// the first change, before anything else is released, and while DMA is unsafe no held buffer goes back (orch-116).
void PhxBringup::lateTrapSweep(bool force) {
    if (!gLateLock)
        return;
    IOLockLock(gLateLock);
    const uint64_t now = fltNs();
    phxlate::sweep(gLate, now, force, lateFlush,
        [](void *md) { static_cast<IOMemoryDescriptor *>(md)->release(); },
        [&](const phxlate::Entry &x, uint64_t off, uint32_t got) {
            const uint64_t age = now - x.freedNs;
            snprintf(gLateLast, sizeof(gLateLast), "pid %d BO %u, %llu B released %llu ms ago: offset 0x%llx reads 0x%08x, "
                     "pattern 0x%08x", x.pid, x.handle, static_cast<unsigned long long>(x.size),
                     static_cast<unsigned long long>(age / 1000000), static_cast<unsigned long long>(off), got,
                     phxlate::pattern(off));
            // the flight record survives the reboot: who, where and what (late_write), then how big and how long held
            fltEvent(kFltEvHang + 12, static_cast<uint32_t>(x.pid), off, (static_cast<uint64_t>(got) << 32) | x.handle);
            fltEvent(kFltEvHang + 13, x.handle, x.size, age);
            IOLog("PhxBringup: LATE WRITE into a released buffer: %s\n", gLateLast);
            failDma(0, "late write into a released buffer (B-54 trap)");   // no lock taken: safe under gLateLock
        },
        [&]() { return dmaSafe(); });
    lateCounters();
    IOLockUnlock(gLateLock);
}

// ---- B-47 display copy (orch-120/121; phx_display_copy.h, phx_display_copy_abi.h) ----------------------------------
// PhxAccel's display pipe hands each finished WindowServer frame here instead of storing it into the scan-out with the
// CPU. The copy runs in a GPU context of the driver's own (vmidAlloc) with CP DMA_DATA packets in a command buffer mapped
// uncached. Two separate steps (orch-121): a self-test between two buffers of the driver's own, with the scan-out not
// mapped at all (debug.phx_dc_selftest, run by hand once the queues are up), and only after it passed the scan-out set-up:
// exactly the GOP surface PhxAMDFB validated and published, the only writable destination. A frame's pages are held
// (retained, prepared) before the copy and given back only after its fence and the acknowledged unmapping; a fence or an
// unmapping that does not complete stops GPU work and keeps everything it may touch.
static volatile SInt64 gDcCopies, gDcFailures, gDcWaitUsMax;
static volatile SInt32 gDcState;      // panel copy: 0 not set up, 1 ready, 2 refused: no retry this boot
static volatile SInt32 gDcSelfTest;   // 0 not run, 1 passed, 2 failed: no retry this boot
static PhxBringup *gDcDriver;
static int sysctlDcSelfTest SYSCTL_HANDLER_ARGS;
SYSCTL_QUAD(_debug, OID_AUTO, phx_dc_copies, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gDcCopies,
            "frames the GPU copied into the scan-out (display copy, B-47)");
SYSCTL_QUAD(_debug, OID_AUTO, phx_dc_failures, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gDcFailures,
            "display copies refused or failed (the caller copies with the CPU and counts it)");
SYSCTL_QUAD(_debug, OID_AUTO, phx_dc_wait_us_max, CTLFLAG_RD | CTLFLAG_LOCKED, (SInt64 *)&gDcWaitUsMax,
            "longest wait for a display copy's fence (us)");
SYSCTL_INT(_debug, OID_AUTO, phx_dc_state, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gDcState, 0,
           "display copy to the panel: 0 not set up, 1 ready, 2 refused");
SYSCTL_PROC(_debug, OID_AUTO, phx_dc_selftest, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED, nullptr, 0, sysctlDcSelfTest, "I",
            "display copy self-test between two driver buffers (scan-out not mapped): write 1 to run once; reads 0 not "
            "run, 1 passed, 2 failed");
static constexpr uint64_t kDcTimeoutNs = 100000000ull;   // 100 ms; a 1920x1200 frame takes about a millisecond
static inline void dcFlush(const void *p) { __asm__ __volatile__("clflush (%0)" ::"r"(p) : "memory"); }
// orch-123: vmMap writes each entry from the first physical address of the page rounded down and does not look at the
// segment's length, so what the display copy maps must be whole, page-aligned physical pages; checked before mapping.
static bool dcPagesOk(IOMemoryDescriptor *md, uint64_t size) {
    for (uint64_t p = 0; p < size; p += 4096) {
        IOByteCount segLen = 0;
        const addr64_t pa = md->getPhysicalSegment(p, &segLen, kIOMemoryMapperNone);
        if (!pa || (pa & 4095) || segLen < 4096)
            return false;
    }
    return true;
}
static int sysctlDcSelfTest SYSCTL_HANDLER_ARGS {
    int v = gDcSelfTest;
    const int err = sysctl_handle_int(oidp, &v, 0, req);
    if (err || !req->newptr)
        return err;
    if (v != 1 || !gDcDriver)
        return EINVAL;
    return gDcDriver->dcRunSelfTest() == kIOReturnSuccess ? 0 : EIO;
}

// No lock held but dcLock. Builds the job, submits it in the display context and waits for its fence. kIOReturnTimeout:
// the fence did not come (GPU work is stopped then) or DMA became unsafe while waiting: what the job touches must stay.
IOReturn PhxBringup::dcRun(uint64_t srcVa, uint32_t srcPitch, uint64_t dstVa, uint32_t dstPitch, uint32_t rowBytes,
                           uint32_t height) {
    uint32_t *ib = static_cast<uint32_t *>(dcIb->getBytesNoCopy());
    const uint32_t dw = phxdc::buildIb(ib, static_cast<uint32_t>(phxdc::kIbBytes / 4), srcVa, srcPitch, dstVa, dstPitch,
                                       rowBytes, height);
    if (!dw)
        return kIOReturnBadArgument;
    for (uint32_t o = 0; o < dw * 4; o += 64)
        dcFlush(reinterpret_cast<uint8_t *>(ib) + o);   // the command buffer is mapped uncached for the CP
    __asm__ __volatile__("mfence" ::: "memory");
    const uint64_t va = phxdc::kIbVa;
    uint64_t seq = 0;
    const IOReturn r = gpuSubmit(dcCtx, true, &va, &dw, 1, &seq, true);
    if (r != kIOReturnSuccess)
        return r;
    const uint64_t t0 = fltNs();
    while (gpuRetired() < seq) {
        if (!dmaSafe())
            return kIOReturnTimeout;
        if (fltNs() - t0 > kDcTimeoutNs) {
            failDma(dcCtx, "display copy did not complete");
            return kIOReturnTimeout;
        }
        IODelay(20);
    }
    const SInt64 us = static_cast<SInt64>((fltNs() - t0) / 1000);
    if (us > gDcWaitUsMax)
        gDcWaitUsMax = us;
    return kIOReturnSuccess;
}

// dcLock held. The display context and its uncached command buffer, made once.
bool PhxBringup::dcEnsureContext() {
    if (dcCtx && dcIb)
        return true;
    if (!dcCtx)
        dcCtx = vmidAlloc();
    if (!dcCtx)
        return false;
    IOBufferMemoryDescriptor *ib = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, phxdc::kIbBytes, PAGE_SIZE);
    if (!ib)
        return false;
    bzero(ib->getBytesNoCopy(), phxdc::kIbBytes);
    const IOReturn m = vmMap(dcCtx, phxdc::kIbVa, ib, 0, phxdc::kIbBytes, PHX_AMDGPU_VM_MTYPE_UC);
    if (m != kIOReturnSuccess) {
        if (m != kIOReturnTimeout)              // Timeout: its entries may be live (no TLB acknowledgement): keep it
            ib->release();
        return false;
    }
    dcIb = ib;
    return true;
}

// dcLock held. Two copies between buffers of the driver's own (one block; rows at different pitches), checked word for
// word including every byte a row copy must leave alone. The buffers go back only after both unmappings are
// acknowledged; a copy or an unmapping that did not complete leaves them mapped and allocated.
bool PhxBringup::dcSelfTest() {
    static constexpr uint32_t kBytes = 64u << 10;
    IOBufferMemoryDescriptor *a = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, kBytes, PAGE_SIZE);
    IOBufferMemoryDescriptor *b = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut, kBytes, PAGE_SIZE);
    if (!a || !b) {
        if (a) a->release();
        if (b) b->release();
        return false;
    }
    uint32_t *pa = static_cast<uint32_t *>(a->getBytesNoCopy()), *pb = static_cast<uint32_t *>(b->getBytesNoCopy());
    for (uint32_t i = 0; i < kBytes / 4; i++) {
        pa[i] = (0x9E3779B1u * (i + 1)) ^ 0x5AA5C33Cu;
        pb[i] = 0;
    }
    auto flushAll = [](const void *p, uint32_t n) {
        for (uint32_t o = 0; o < n; o += 64) dcFlush(static_cast<const uint8_t *>(p) + o);
        __asm__ __volatile__("mfence" ::: "memory");
    };
    flushAll(pa, kBytes);
    flushAll(pb, kBytes);
    if (!dcPagesOk(a, kBytes) || !dcPagesOk(b, kBytes)) {
        a->release();
        b->release();
        return false;
    }
    // a mapping that returned Timeout wrote its entries without a TLB acknowledgement: treated as live (orch-122)
    const IOReturn ma = vmMap(dcCtx, phxdc::kTestVa, a, 0, kBytes, 0);
    const IOReturn mb = ma == kIOReturnSuccess ? vmMap(dcCtx, phxdc::kTestVa + kBytes, b, 0, kBytes, PHX_AMDGPU_VM_PAGE_WRITEABLE)
                                               : kIOReturnNotReady;
    const bool mappedA = ma == kIOReturnSuccess, mappedB = mb == kIOReturnSuccess;
    bool ok = mappedB, hung = ma == kIOReturnTimeout || mb == kIOReturnTimeout;
    if (ok) {                                   // 1: one block, equal pitches
        const IOReturn r = dcRun(phxdc::kTestVa, 1024, phxdc::kTestVa + kBytes, 1024, 1024, kBytes / 1024);
        hung = hung || r == kIOReturnTimeout;
        ok = r == kIOReturnSuccess;
        flushAll(pb, kBytes);
        ok = ok && !memcmp(pa, pb, kBytes);
    }
    if (ok) {                                   // 2: 64 rows of 256 B, source pitch 1024, destination pitch 512
        bzero(pb, kBytes);
        flushAll(pb, kBytes);
        const IOReturn r = dcRun(phxdc::kTestVa, 1024, phxdc::kTestVa + kBytes, 512, 256, 64);
        hung = hung || r == kIOReturnTimeout;
        ok = r == kIOReturnSuccess;
        flushAll(pb, kBytes);
        for (uint32_t y = 0; ok && y < 64; y++) {
            ok = !memcmp(pb + y * 128, pa + y * 256, 256);
            for (uint32_t i = 64; ok && i < 128; i++)   // the rest of each destination row stays zero
                ok = !pb[y * 128 + i];
        }
        for (uint32_t i = 64 * 128; ok && i < kBytes / 4; i++)
            ok = !pb[i];
    }
    if (hung) {
        IOLog("PhxBringup: display copy self-test: a copy or a mapping did not complete; its buffers stay\n");
        return false;
    }
    const bool unB = !mappedB || vmUnmap(dcCtx, phxdc::kTestVa + kBytes, kBytes) == kIOReturnSuccess;
    const bool unA = !mappedA || (unB && vmUnmap(dcCtx, phxdc::kTestVa, kBytes) == kIOReturnSuccess);
    if (!unA || !unB) {
        IOLog("PhxBringup: display copy self-test: an unmapping was not acknowledged; its buffers stay\n");
        return false;
    }
    a->release();
    b->release();
    IOLog("PhxBringup: display copy self-test %s\n", ok ? "passed" : "FAILED");
    return ok;
}

// debug.phx_dc_selftest = 1: once per boot, with the queues up and the scan-out not mapped.
IOReturn PhxBringup::dcRunSelfTest() {
    if (!gpuReady() || !dmaSafe() || !faultModeVerified())
        return kIOReturnNotReady;
    if (!dcLock) {
        IOLock *l = IOLockAlloc();
        if (l && !OSCompareAndSwapPtr(nullptr, l, reinterpret_cast<void *volatile *>(&dcLock)))
            IOLockFree(l);
        if (!dcLock)
            return kIOReturnNoMemory;
    }
    IOLockLock(dcLock);
    IOReturn r = kIOReturnSuccess;
    if (gDcSelfTest == 1)
        r = kIOReturnSuccess;
    else if (gDcSelfTest == 2)
        r = kIOReturnNotPermitted;
    else if (!dcEnsureContext()) {
        gDcSelfTest = 2;
        r = kIOReturnNoResources;
    } else {
        gDcSelfTest = dcSelfTest() ? 1 : 2;
        r = gDcSelfTest == 1 ? kIOReturnSuccess : kIOReturnIOError;
    }
    IOLockUnlock(dcLock);
    return r;
}

// The scan-out PhxAMDFB validated (whole surface inside the VRAM aperture, B-73) and published: the only destination.
bool PhxBringup::dcScanoutMatches(uint64_t phys, uint32_t width, uint32_t height, uint32_t pitch) {
    IOService *fb = IOService::copyMatchingService(IOService::serviceMatching("PhxAMDFB"));
    if (!fb)
        return false;
    auto num = [fb](const char *key, uint64_t *out) {
        OSObject *o = fb->copyProperty(key);
        OSNumber *n = OSDynamicCast(OSNumber, o);
        if (n)
            *out = n->unsigned64BitValue();
        if (o)
            o->release();
        return n != nullptr;
    };
    uint64_t p = 0, w = 0, h = 0, r = 0;
    const bool ok = num("phx-scanout-phys", &p) && num("phx-scanout-width", &w) && num("phx-scanout-height", &h) &&
                    num("phx-scanout-pitch", &r) && p == phys && w == width && h == height && r == pitch;
    fb->release();
    return ok;
}

// Once per boot, after the self-test passed: the scan-out at scanoutPhys must be exactly PhxAMDFB's published GOP
// surface, its page-rounded range inside the VRAM and clear of the flight record; mapped writable in the display context.
IOReturn PhxBringup::displayCopySetup(uint64_t scanoutPhys, uint32_t width, uint32_t height, uint32_t pitch) {
    if (!gpuReady() || !dmaSafe() || !faultModeVerified() || !fbAperPhys || !fbPhys || !dcLock)
        return kIOReturnNotReady;
    IOLockLock(dcLock);
    IOReturn r = kIOReturnSuccess;
    uint64_t bytes = 0;
    const uint64_t vram = fbSize < fbAperLen ? fbSize : fbAperLen;
    if (gDcState == 1) {
        r = (scanoutPhys == fbAperPhys + dcOff && width == dcW && height == dcH && pitch == dcPitch) ? kIOReturnSuccess
                                                                                                   : kIOReturnBadArgument;
    } else if (gDcState == 2 || gDcSelfTest == 2) {
        r = kIOReturnNotPermitted;
    } else if (gDcSelfTest != 1 || !dcIb) {
        r = kIOReturnNotReady;                  // the self-test has not run yet
    } else if (scanoutPhys < fbAperPhys || !dcScanoutMatches(scanoutPhys, width, height, pitch) ||
               !phxdc::regionOk(scanoutPhys - fbAperPhys, width, height, pitch, vram, kFltOff, kFltSize, &bytes)) {
        IOLog("PhxBringup: display copy: scan-out 0x%llx %ux%u pitch %u is not PhxAMDFB's GOP surface in VRAM\n",
              static_cast<unsigned long long>(scanoutPhys), width, height, pitch);
        gDcState = 2;
        r = kIOReturnBadArgument;
    } else {
        const uint64_t off = scanoutPhys - fbAperPhys;
        dcDst = IOMemoryDescriptor::withPhysicalAddress(fbPhys + off, bytes, kIODirectionInOut);
        // the scan-out is device memory of the GPU's own: a Timeout here leaves nothing to keep, only refuses the panel
        if (!dcDst || vmMap(dcCtx, phxdc::kDstVa, dcDst, 0, bytes, PHX_AMDGPU_VM_PAGE_WRITEABLE) != kIOReturnSuccess) {
            gDcState = 2;
            r = kIOReturnNoResources;
        } else {
            dcOff = off;
            dcBytes = bytes;
            dcW = width;
            dcH = height;
            dcPitch = pitch;
            gDcState = 1;
            IOLog("PhxBringup: display copy to the panel ready: VRAM +0x%llx %ux%u pitch %u\n",
                  static_cast<unsigned long long>(off), width, height, pitch);
        }
    }
    IOLockUnlock(dcLock);
    return r;
}

// One frame. src is retained and prepared before anything is mapped or submitted; it goes back only after the copy's
// fence and the acknowledged unmapping. kIOReturnTimeout: the copy or the unmapping did not complete: src stays held and
// mapped for good, and the frame is not counted as copied.
IOReturn PhxBringup::displayCopy(IOMemoryDescriptor *src, uint64_t srcBytes, uint32_t srcPitch, uint32_t width, uint32_t height) {
    if (!dcLock || gDcState != 1)
        return kIOReturnNotReady;
    if (!src || width != dcW || height != dcH || srcPitch < static_cast<uint64_t>(width) * 4 || (srcPitch & 3)) {
        OSIncrementAtomic64(&gDcFailures);
        return kIOReturnBadArgument;
    }
    const uint64_t need = static_cast<uint64_t>(srcPitch) * (height - 1) + static_cast<uint64_t>(width) * 4;
    const uint64_t mapped = (static_cast<uint64_t>(srcPitch) * height + 4095) & ~4095ull;
    if (srcBytes < need || src->getLength() < mapped) {
        OSIncrementAtomic64(&gDcFailures);
        return kIOReturnBadArgument;
    }
    IOLockLock(dcLock);
    src->retain();
    IOReturn r = src->prepare();
    if (r != kIOReturnSuccess) {
        src->release();
    } else if (!dcPagesOk(src, mapped)) {
        r = kIOReturnBadArgument;               // nothing mapped, nothing submitted
        src->complete();
        src->release();
    } else if ((r = vmMap(dcCtx, phxdc::kSrcVa, src, 0, mapped, 0)) != kIOReturnSuccess) {
        if (r != kIOReturnTimeout) {            // Timeout: entries written, no TLB acknowledgement: src stays held
            src->complete();
            src->release();
        }
    } else {
        r = dcRun(phxdc::kSrcVa, srcPitch, phxdc::kDstVa, dcPitch, width * 4, height);
        if (r != kIOReturnTimeout) {
            if (vmUnmap(dcCtx, phxdc::kSrcVa, mapped) == kIOReturnSuccess) {
                src->complete();
                src->release();
            } else {
                r = kIOReturnTimeout;           // the mapping may still be live: src stays held
            }
        }
    }
    OSIncrementAtomic64(r == kIOReturnSuccess ? &gDcCopies : &gDcFailures);
    IOLockUnlock(dcLock);
    return r;
}

IOReturn PhxBringup::callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4) {
    if (fn && fn->isEqualTo(PHX_DC_FN_SEQ)) {   // orch-124: PhxAccel waits for a dead WindowServer's GPU work with this
        PhxDisplayCopyRequest *q = static_cast<PhxDisplayCopyRequest *>(p1);
        if (!q || q->version != PHX_DC_ABI_VERSION)
            return kIOReturnBadArgument;
        q->status = static_cast<unsigned int>(kIOReturnNotReady);
        if (!gpuLock)
            return kIOReturnSuccess;
        IOLockLock(gpuLock);   // orch-125: the state and both sequences from one moment
        if (gpuReadyLocked() && dmaSafe() && !suspended && !isSleeping) {
            q->scanoutPhys = gSeq;
            q->srcBytes = gpuRetiredLocked();
            q->status = kIOReturnSuccess;
        }
        IOLockUnlock(gpuLock);
        return kIOReturnSuccess;
    }
    if (fn && (fn->isEqualTo(PHX_DC_FN_SETUP) || fn->isEqualTo(PHX_DC_FN_COPY))) {
        PhxDisplayCopyRequest *q = static_cast<PhxDisplayCopyRequest *>(p1);
        if (!q || q->version != PHX_DC_ABI_VERSION)
            return kIOReturnBadArgument;
        const IOReturn r = fn->isEqualTo(PHX_DC_FN_SETUP)
            ? displayCopySetup(q->scanoutPhys, q->width, q->height, q->dstPitch)
            : displayCopy(static_cast<IOMemoryDescriptor *>(q->src), q->srcBytes, q->srcPitch, q->width, q->height);
        q->status = static_cast<unsigned int>(r);
        return kIOReturnSuccess;
    }
    return IOService::callPlatformFunction(fn, wait, p1, p2, p3, p4);
}

// After every bring-up (adoption of the first queue, gpuLock held): point the fault default address at a page of our own,
// then choose redirect or stop-on-fault, and believe only what reads back (orch-109). The default address matters in
// both modes: the contexts' *_ENABLE_DEFAULT bits (VM_CONTEXT_CNTL 0x01fffe07) send faulting accesses there too, and
// until this runs it still holds the bring-up's value, a page of Linux's that is a random page under macOS. Without a
// full, aligned, wired page of ours, or when a register does not read back what was written, faultMode stays
// unverified and gpuSubmit refuses work: a GPU fault must never write into a page we do not own.
static constexpr uint32_t kFaultCntlRedirect = 0x3ffffffc, kFaultCntlStop = 0x2;
static volatile SInt32 gVmFaultMode = 0, gVmFaultSetupFails = 0, gVmFaultRegsLost = 0, gVmFaultRefused = 0;
SYSCTL_INT(_debug, OID_AUTO, phx_vm_fault_mode, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gVmFaultMode, 0,
           "GPUVM fault handling as read back: 0 unverified (no GPU work accepted), 1 redirect to our page, 2 stop");
SYSCTL_INT(_debug, OID_AUTO, phx_vm_fault_setup_fails, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gVmFaultSetupFails, 0,
           "fault setups that could not be verified (no page, or a register that did not read back)");
SYSCTL_INT(_debug, OID_AUTO, phx_vm_fault_regs_lost, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gVmFaultRegsLost, 0,
           "times the verified fault registers were found changed (re-applied)");
SYSCTL_INT(_debug, OID_AUTO, phx_vm_fault_refused, CTLFLAG_RD | CTLFLAG_LOCKED, (int *)&gVmFaultRefused, 0,
           "submissions refused while the fault setup was unverified");
void PhxBringup::vmFaultSetup() {
    faultMode = kFaultUnverified;
    gVmFaultMode = 0;
    if (!mmio)
        return;
    if (!faultPage) {
        IOBufferMemoryDescriptor *page = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
            kernel_task, kIODirectionInOut | kIOMemoryPhysicallyContiguous, 4096, 0x000000FFFFFFF000ull);
        const bool prepared = page && page->prepare() == kIOReturnSuccess;
        IOByteCount segLen = 0;
        const addr64_t pa = prepared ? page->getPhysicalSegment(0, &segLen, kIOMemoryMapperNone) : 0;
        if (!pa || segLen < 4096 || (pa & 4095) || (pa >> 40) || !page->getBytesNoCopy()) {
            if (prepared)
                page->complete();
            if (page)
                page->release();
            OSIncrementAtomic(&gVmFaultSetupFails);
            IOLog("PhxBringup: vm fault: no full aligned page of our own (pa 0x%llx, segment %llu): GPU work refused\n",
                  static_cast<unsigned long long>(pa), static_cast<unsigned long long>(segLen));
            return;
        }
        bzero(page->getBytesNoCopy(), 4096);
        faultPage = page;
        faultPagePhys = pa;
    }
    const uint32_t lo = static_cast<uint32_t>(faultPagePhys >> 12), hi = static_cast<uint32_t>(faultPagePhys >> 44);
    const uint32_t want = gVmFaultRedirect ? kFaultCntlRedirect : kFaultCntlStop;
    GfxGuard awake(this);
    wreg(kRegFaultDefLo, lo);
    wreg(kRegFaultDefHi, hi);
    const uint32_t gotLo = rreg(kRegFaultDefLo), gotHi = rreg(kRegFaultDefHi);
    if (gotLo != lo || gotHi != hi) {
        wreg(kRegFaultCntl, kFaultCntlStop);
        OSIncrementAtomic(&gVmFaultSetupFails);
        IOLog("PhxBringup: vm fault: default address reads back 0x%x:%08x, wrote 0x%x:%08x: GPU work refused\n",
              gotHi, gotLo, hi, lo);
        return;
    }
    wreg(kRegFaultCntl, want);
    const uint32_t gotCntl = rreg(kRegFaultCntl);
    if (gotCntl != want) {
        OSIncrementAtomic(&gVmFaultSetupFails);
        IOLog("PhxBringup: vm fault: CNTL reads back 0x%x, wrote 0x%x: GPU work refused\n", gotCntl, want);
        return;
    }
    faultDefLo = lo;
    faultDefHi = hi;
    faultCntl = gotCntl;
    faultMode = gotCntl == kFaultCntlRedirect ? kFaultRedirect : kFaultStop;   // the mode the hardware reads back
    gVmFaultMode = static_cast<SInt32>(faultMode);
    IOLog("PhxBringup: vm fault: %s, default page 0x%llx (CNTL 0x%x, verified)\n",
          faultMode == kFaultRedirect ? "redirect" : "stop on fault", static_cast<unsigned long long>(faultPagePhys), gotCntl);
}

// The verified registers still hold (bit 0 of CNTL is the status-clear strobe vmFaultCheck pulses).
bool PhxBringup::faultRegsHold() const {
    GfxGuard awake(this);
    return rreg(kRegFaultDefLo) == faultDefLo && rreg(kRegFaultDefHi) == faultDefHi &&
           (rreg(kRegFaultCntl) & ~1u) == faultCntl;
}

// gpuLock held: the registers no longer hold the verified setup. Work is refused until it verifies again.
void PhxBringup::faultLostLocked() {
    faultMode = kFaultUnverified;
    gVmFaultMode = 0;
    OSIncrementAtomic(&gVmFaultRegsLost);
    fltEvent(kFltEvHang + 11, faultDefLo, faultDefHi, faultCntl);
    IOLog("PhxBringup: vm fault: registers changed since the verified setup; GPU work refused until it is applied again\n");
}

// From the 500 ms tick: a verified setup whose registers changed (a reset the driver did not see) is applied again;
// an unverified one is tried again. Serialized with the setup, the submit gate and sleep (gpuLock), and touching the
// registers only on a GPU that is powered, ready and DMA-safe as seen under that lock (orch-110).
void PhxBringup::vmFaultVerify() {
    if (!mmio || !gpuLock)
        return;
    IOLockLock(gpuLock);
    if (!suspended && !isSleeping && gpuReadyLocked() && dmaSafe() && (!faultModeVerified() || !faultRegsHold())) {
        if (faultModeVerified())
            faultLostLocked();
        vmFaultSetup();
    }
    IOLockUnlock(gpuLock);
}

// From the 500 ms tick: record a latched fault with its owner, then clear the latch for the next one.
void PhxBringup::vmFaultCheck() {
    if (!mmio || !gpuLock)
        return;
    // orch-110/111: the status read and its clear strobe are serialized with the fault setup and with sleep (gpuLock),
    // on a GPU powered, ready and DMA-safe as seen under that lock (after a DMA stop the latched fault stays for the
    // evidence). The VMID's owner is taken under the same lock, so a later rebind cannot pass the fault to another
    // client. The owner's mappings and the walk below take their own locks.
    uint32_t st = 0, lo = 0, hi = 0, ctx = 0;
    IOLockLock(gpuLock);
    if (!suspended && !isSleeping && gpuReadyLocked() && dmaSafe()) {
        GfxGuard awake(this);
        st = rreg(kRegFaultStatus);
        if (st) {
            lo = rreg(kRegFaultAddrLo);
            hi = rreg(kRegFaultAddrHi);
            const uint32_t cntl = rreg(kRegFaultCntl);
            wreg(kRegFaultCntl, cntl | 1u);                    // CLEAR_PROTECTION_FAULT_STATUS_ADDR
            wreg(kRegFaultCntl, cntl & ~1u);
            ctx = hwVmidCtx((st >> 20) & 0xf);
        }
    }
    IOLockUnlock(gpuLock);
    if (!st)
        return;
    const uint32_t vmid = (st >> 20) & 0xf;
    const uint64_t va = (static_cast<uint64_t>(hi & 0xf) << 44) | (static_cast<uint64_t>(lo) << 12);
    char who[256];
    uint64_t rec[3] = {0, 0, 0};
    if (ctx)
        phxFaultOwner(ctx, va, who, sizeof(who), rec);
    else
        snprintf(who, sizeof(who), "kernel VMID or unbound");
    snprintf(gVmLastFault, sizeof(gVmLastFault), "status 0x%08x VMID %u %s%s%s%s va 0x%llx | %s", st, vmid,
             (st >> 18) & 1 ? "write" : "read", (st >> 8) & 1 ? " mapping-error" : "",
             (st >> 4) & 0xf ? " permission" : "", (st >> 1) & 7 ? " walker-error" : "", static_cast<unsigned long long>(va),
             who);
    fltEvent(kFltEvVmFault, st, va, ctx);
    // The owner survives a reset only in the flight record (E9 lost it: IOLog does not reach the unified log here):
    // pid, the client's last submission with the retired sequence above it, and the mapping state.
    fltEvent(kFltEvHang + 7, static_cast<uint32_t>(rec[0]), (gpuRetired() << 32) | (rec[1] & 0xffffffffull), rec[2]);
    // B-54: what the walker found for this VA (read up to one 500 ms tick after the fault): a permission fault on an
    // entry the driver never writes without READ means a PDE read as a PTE, or a corrupted entry.
    uint64_t walk[4] = {0, 0, 0, 0};
    const uint32_t levels = ctx ? vmWalk(ctx, va, walk) : 0u;
    fltEvent(kFltEvHang + 8, levels, walk[0], walk[1]);
    fltEvent(kFltEvHang + 9, levels, walk[2], walk[3]);
    {
        const size_t used = strlen(gVmLastFault);   // snprintf above always terminates it
        snprintf(gVmLastFault + used, sizeof(gVmLastFault) - used, " | walk %u%s: %llx %llx %llx %llx", levels & 0xff,
                 (levels & 0x100) ? " INTO-PAGE-TABLES" : "", static_cast<unsigned long long>(walk[0]),
                 static_cast<unsigned long long>(walk[1]), static_cast<unsigned long long>(walk[2]),
                 static_cast<unsigned long long>(walk[3]));
    }
    const int k = OSIncrementAtomic(&gVmFaults) + 1;
    if (k <= 20 || k % 100 == 0)
        IOLog("PhxBringup: GPUVM fault #%d: %s\n", k, gVmLastFault);
}

// ---- why the last boot ended -----------------------------------------------------------------------------
// Sudden resets on these APUs leave no panic report and no log: the machine is just reset. Two records survive into
// the next boot and say why. Read once here, before anything else touches them; debug.phx_last_reset holds the result.
//  - FCH::PM::S5_RESET_STATUS (ACPI MMIO 0xFED80300 + 0xC0): one bit per cause (thermal trip, 4 s power button,
//    CF9 reset, watchdog, data fabric sync flood, ...), the register Linux >= 6.16 prints as "Previous system reset
//    reason". Write-one-to-clear; cleared after reading, as Linux does, so the next boot shows only the next reset.
//  - Machine-check banks: an uncorrected error that ends in a sync flood stays in MCi_STATUS over the warm reset.
//    xnu clears them only for CPU families 6 and 0xF (machine_check.c), so on a Zen (family 0x19) they are still there.
//    Read on the boot CPU: the shared banks (data fabric, memory controllers, L3) and that core's own.
static char gLastReset[768];
SYSCTL_STRING(_debug, OID_AUTO, phx_last_reset, CTLFLAG_RD | CTLFLAG_LOCKED, gLastReset, sizeof(gLastReset),
              "FCH S5_RESET_STATUS and valid machine-check banks found at boot");
static int gLastResetFch = -1;
static bool gLastResetUp = false;
SYSCTL_INT(_debug, OID_AUTO, phx_last_reset_fch, CTLFLAG_RD | CTLFLAG_LOCKED, &gLastResetFch, 0,
           "FCH S5_RESET_STATUS at boot (-1 unreadable)");

static inline void phxCpuid(uint32_t leaf, uint32_t r[4]) {
    __asm__ volatile("cpuid" : "=a"(r[0]), "=b"(r[1]), "=c"(r[2]), "=d"(r[3]) : "a"(leaf), "c"(0));
}

static void readLastReset() {
    static bool done = false;
    if (done)
        return;
    done = true;
    size_t o = 0;
#define put(...) do { if (o < sizeof(gLastReset)) \
        o += static_cast<size_t>(snprintf(gLastReset + o, sizeof(gLastReset) - o, __VA_ARGS__)); } while (0)

    uint32_t fch = 0xffffffffu;
    if (IOMemoryDescriptor *md = IOMemoryDescriptor::withPhysicalAddress(0xFED80000ull, 0x1000, kIODirectionInOut)) {
        if (IOMemoryMap *mm = md->map(kIOMapInhibitCache)) {
            volatile uint32_t *r = reinterpret_cast<volatile uint32_t *>(mm->getVirtualAddress() + 0x300 + 0xC0);
            fch = *r;
            if (fch != 0 && fch != 0xffffffffu)
                *r = fch;                                   // write one to clear
            mm->release();
        }
        md->release();
    }
    if (fch == 0xffffffffu) {
        put("fch_s5=unreadable");
    } else {
        gLastResetFch = static_cast<int>(fch);
        put("fch_s5=0x%08x", fch);
        static const struct { uint8_t bit; const char *why; } kWhy[] = {
            {0, "thermtrip"}, {1, "power-button-4s"}, {2, "shutdown-pin"}, {9, "cpu-thermal-limit"},
            {16, "reset-pin"}, {17, "pci-reset"}, {18, "cf9=4"}, {19, "cf9=6"}, {20, "cf9=e"},
            {21, "acpi-state-transition"}, {22, "kbrst"}, {23, "cpu-shutdown"}, {24, "failed-boot-timer"},
            {25, "watchdog"}, {26, "asf-reset"}, {27, "df-sync-flood"}, {29, "fch-mp1-handshake"},
            {30, "parity"}, {31, "sw-sync-flood"}};
        for (const auto &w : kWhy)
            if (fch & (1u << w.bit))
                put(" %s", w.why);
    }

    uint32_t c[4];
    phxCpuid(1, c);
    if (!(c[3] & (1u << 14)) || !(c[3] & (1u << 7))) {   // CPUID.1:EDX MCA, MCE
        put("; mca=absent");
    } else {
        const unsigned banks = static_cast<unsigned>(phxRdmsr(0x179) & 0xff);   // MCG_CAP
        phxCpuid(0x80000000u, c);
        bool smca = false;
        if (c[0] >= 0x80000007u) {
            phxCpuid(0x80000007u, c);
            smca = c[1] & (1u << 3);                         // CPUID 8000_0007 EBX: ScalableMca
        }
        put("; mcg_status=0x%llx banks=%u", static_cast<unsigned long long>(phxRdmsr(0x17a)), banks);
        unsigned valid = 0;
        for (unsigned i = 0; i < banks && i < 32; i++) {
            const uint64_t st = phxRdmsr(0x401 + 4 * i);     // MCi_STATUS (legacy alias of MCA_STATUS)
            if (!(st >> 63))
                continue;
            valid++;
            const uint64_t addr = (st >> 58) & 1 ? phxRdmsr(0x402 + 4 * i) : 0;
            const uint64_t ipid = smca ? phxRdmsr(0xC0002005u + 0x10 * i) : 0;
            const uint64_t synd = smca && ((st >> 53) & 1) ? phxRdmsr(0xC0002006u + 0x10 * i) : 0;
            put("; bank%u status=0x%016llx%s%s addr=0x%llx ipid=0x%016llx synd=0x%llx", i,
                static_cast<unsigned long long>(st), (st >> 61) & 1 ? " UC" : "", (st >> 57) & 1 ? " PCC" : "",
                static_cast<unsigned long long>(addr), static_cast<unsigned long long>(ipid),
                static_cast<unsigned long long>(synd));
        }
        if (!valid)
            put("; no valid machine-check bank");
    }
    sysctl_register_oid(&sysctl__debug_phx_last_reset);
    sysctl_register_oid(&sysctl__debug_phx_last_reset_fch);
    gLastResetUp = true;
    IOLog("PhxBringup: last reset: %s\n", gLastReset);
#undef put
}

// ---- service ---------------------------------------------------------------------------------------------

bool PhxBringup::start(IOService *provider) {
    int dummy = 0;
    if (PE_parse_boot_argn("-phxbringupoff", &dummy, sizeof(dummy)))
        return false;
    if (!IOService::start(provider))
        return false;
    readLastReset();
    pci = OSDynamicCast(IOPCIDevice, provider);
    if (!pci)
        return false;
    pci->retain();
    {
        uint16_t v = pci->configRead16(0);
        uint16_t d = pci->configRead16(2);
        pciDeviceId = d;
        uint8_t rev = pci->configRead8(8);
        uint16_t sv = pci->configRead16(0x2c);
        uint16_t sd = pci->configRead16(0x2e);
        topology = phx_find_topology(v, d, rev, sv, sd);
        if (topology) {
            setProperty("phx-topology-cu", topology->cu_active_number, 32);
            setProperty("phx-topology-rb", topology->num_rb_pipes, 32);
            IOLog("PhxBringup: topology matched: %u active CUs, %u RBs for device 0x%04x:0x%04x\n",
                  topology->cu_active_number, topology->num_rb_pipes, v, d);
        }
    }
    PMinit();
    provider->joinPMtree(this);
    static IOPMPowerState pmStates[2] = {
        { 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 },
        { 1, IOPMDeviceUsable, IOPMPowerOn, IOPMPowerOn, 0, 0, 0, 0, 0, 0, 0, 0 }
    };
    registerPowerDriver(this, pmStates, 2);
    {   // the GPU must be a bus master before it can DMA to/from system memory (page tables, user BOs)
        uint16_t cmd = pci->configRead16(kIOPCIConfigCommand);
        setProperty("phx-pci-cmd-before", cmd, 16);
        pci->setBusMasterEnable(true);
        pci->setMemoryEnable(true);
        setProperty("phx-pci-cmd-after", pci->configRead16(kIOPCIConfigCommand), 16);
    }
    mmio = pci->mapDeviceMemoryWithRegister(kIOPCIConfigBaseAddress5);
    fbAper = pci->mapDeviceMemoryWithRegister(kIOPCIConfigBaseAddress0);
    if (fbAper) {
        fbAperLen = fbAper->getLength();
        fbAperPhys = fbAper->getPhysicalAddress();
    }
    doorbellMap = pci->mapDeviceMemoryWithRegister(kIOPCIConfigBaseAddress2);
    smuLock = IOLockAlloc();
    gpuLock = IOLockAlloc();
    rlcLock = IOLockAlloc();
    if (!gClientsLock)
        gClientsLock = IOLockAlloc();
    gDcDriver = this;   // debug.phx_dc_selftest runs the display copy self-test on this driver
    if (!gVmSysctlUp) {
        sysctl_register_oid(&sysctl__debug_phx_vm_fault_redirect);
        sysctl_register_oid(&sysctl__debug_phx_vm_faults);
        sysctl_register_oid(&sysctl__debug_phx_vm_last_fault);
        sysctl_register_oid(&sysctl__debug_phx_vm_fault_mode);
        sysctl_register_oid(&sysctl__debug_phx_vm_fault_setup_fails);
        sysctl_register_oid(&sysctl__debug_phx_vm_fault_regs_lost);
        sysctl_register_oid(&sysctl__debug_phx_vm_fault_refused);
        sysctl_register_oid(&sysctl__debug_phx_late_checked_pages);
        sysctl_register_oid(&sysctl__debug_phx_late_skipped_pages);
        sysctl_register_oid(&sysctl__debug_phx_late_hits);
        sysctl_register_oid(&sysctl__debug_phx_late_held_bytes);
        sysctl_register_oid(&sysctl__debug_phx_late_last);
        sysctl_register_oid(&sysctl__debug_phx_dc_copies);
        sysctl_register_oid(&sysctl__debug_phx_dc_failures);
        sysctl_register_oid(&sysctl__debug_phx_dc_wait_us_max);
        sysctl_register_oid(&sysctl__debug_phx_dc_state);
        sysctl_register_oid(&sysctl__debug_phx_dc_selftest);
        gVmSysctlUp = true;
    }
    gfxLock = IOLockAlloc();
    uint32_t dbg = 0;
    debug = PE_parse_boot_argn("phxdebug", &dbg, sizeof(dbg)) && dbg == 1;
    if (mmio) {
        readFbLayout();
        fltInit(fbPhys);
        setProperty("phx-flight-ready", gFlt != nullptr);
        wdtProbe();
        // HDP flush window: the NBIO remap register holds the BAR5 byte offset where writing 0 flushes the
        // host data path. Accept it only if it is a plausible dword offset inside our MMIO aperture.
        uint32_t remap = rreg(PHX_NBIO_REMAP_HDP_MEM_FLUSH_CNTL);
        if (remap && remap != 0xFFFFFFFFu && (remap & 3) == 0 && remap + 4 <= mmio->getLength())
            hdpFlushDword = remap >> 2;
        setProperty("phx-hdp-flush-dword", hdpFlushDword, 32);
    }
    setProperty("phx-build", PHX_KEXT_BUILD, 32);
    setProperty("phx-tlb-timeout-us", kTlbTimeoutUs, 32);
    setProperty("phx-stage", "E3");
    setProperty("phx-debug", debug);
    setProperty("phx-fb-aper-phys", fbAperPhys, 64);
    setProperty("phx-fb-aper-len", fbAperLen, 64);
    IOLog("PhxBringup: service up (mmio %s, bar0 %s %llu MiB, debug %d)\n", mmio ? "mapped" : "unmapped",
          fbAper ? "mapped" : "unmapped", (unsigned long long)(fbAperLen >> 20), debug);
    hangCall = thread_call_allocate(hangTick, this);
    if (hangCall) {
        uint64_t d;
        clock_interval_to_deadline(500, kMillisecondScale, &d);
        thread_call_enter_delayed(hangCall, d);
    }
    // power management starts 15 s in: telemetry only unless debug.phx_pm_mode asks for more
    pmCall = thread_call_allocate(pmTick, this);
    if (pmCall) {
        uint64_t d;
        clock_interval_to_deadline(15000, kMillisecondScale, &d);
        thread_call_enter_delayed(pmCall, d);
    }
    registerService();
    return true;
}

void PhxBringup::stop(IOService *provider) {
    gDcDriver = nullptr;
    gWdtSuspended = true;
    wdtStop("driver stop");
    lateTrapSweep(true);   // B-54 trap: release what is intact; a changed buffer stays
    if (gWdtSysctlUp) {
        sysctl_unregister_oid(&sysctl__debug_phx_wdt_enable);
        sysctl_unregister_oid(&sysctl__debug_phx_wdt_state);
        sysctl_unregister_oid(&sysctl__debug_phx_wdt_info);
        sysctl_unregister_oid(&sysctl__debug_phx_alive);
        sysctl_unregister_oid(&sysctl__debug_phx_cstate);
        sysctl_unregister_oid(&sysctl__debug_phx_cc6);
        sysctl_unregister_oid(&sysctl__debug_phx_ktext_hits);
        sysctl_unregister_oid(&sysctl__debug_phx_ktext_on);
        sysctl_unregister_oid(&sysctl__debug_phx_ktext_last);
        gWdtSysctlUp = false;
    }
    if (gVmSysctlUp) {
        sysctl_unregister_oid(&sysctl__debug_phx_vm_fault_redirect);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_faults);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_last_fault);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_fault_mode);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_fault_setup_fails);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_fault_regs_lost);
        sysctl_unregister_oid(&sysctl__debug_phx_vm_fault_refused);
        sysctl_unregister_oid(&sysctl__debug_phx_late_checked_pages);
        sysctl_unregister_oid(&sysctl__debug_phx_late_skipped_pages);
        sysctl_unregister_oid(&sysctl__debug_phx_late_hits);
        sysctl_unregister_oid(&sysctl__debug_phx_late_held_bytes);
        sysctl_unregister_oid(&sysctl__debug_phx_late_last);
        sysctl_unregister_oid(&sysctl__debug_phx_dc_copies);
        sysctl_unregister_oid(&sysctl__debug_phx_dc_failures);
        sysctl_unregister_oid(&sysctl__debug_phx_dc_wait_us_max);
        sysctl_unregister_oid(&sysctl__debug_phx_dc_state);
        sysctl_unregister_oid(&sysctl__debug_phx_dc_selftest);
        gVmSysctlUp = false;
    }
    // faultPage is kept: the GPU may still be pointed at it, and freeing it would let a late fault write into a page
    // the kernel has handed to someone else (4 KiB, and this kext is not unloaded in practice)
    if (gLastResetUp) {
        sysctl_unregister_oid(&sysctl__debug_phx_last_reset);
        sysctl_unregister_oid(&sysctl__debug_phx_last_reset_fch);
        gLastResetUp = false;
    }
    if (hangCall) {
        hangStop = true;   // a tick running now does not arm the next one
        thread_call_cancel_wait(hangCall);
        thread_call_free(hangCall);
        hangCall = nullptr;
    }
    // The hang tick is the only scanner and can no longer be using this buffer.
    gKtOn = 0;
    if (gKtCopy) {
        IOFree(gKtCopy, gKtLen);
        gKtCopy = nullptr;
        gKtLive = nullptr;
        gKtLen = 0;
    }
    if (pmCall) {
        pmStop = true;
        thread_call_cancel_wait(pmCall);
        thread_call_free(pmCall);
        pmCall = nullptr;
        if (pmReady && pmModeApplied && gPm.dpmMax)
            pmSetRange(gPm.dpmMin, gPm.dpmMax);   // hand the PMFW its own range back
        if (gfxPgOn) {
            gPmGfxoff = 0;
            gfxoffPolicy();                       // GFX on and RLC power gating off before the kext goes
        }
    }
    if (gSysctlUp) {
        sysctl_unregister_oid(&sysctl__debug_phxbos_flush);
        sysctl_unregister_oid(&sysctl__debug_phxbos_flush_bytes);
        sysctl_unregister_oid(&sysctl__debug_phx_hang_ms);
        sysctl_unregister_oid(&sysctl__debug_phx_hang_kills);
        for (struct sysctl_oid *o : kPmOids)
            sysctl_unregister_oid(o);
        for (struct sysctl_oid *o : kMemOids)
            sysctl_unregister_oid(o);
        gSysctlUp = 0;
    }
    clearRing();
    if (fbAper) {
        fbAper->release();
        fbAper = nullptr;
    }
    if (sysBuf) {
        sysBuf->release();
        sysBuf = nullptr;
    }
    gq[0].ready = gq[1].ready = false;
    publishGpuStateLocked();
    for (VmCtx &c : vm) {
        if (c.busy || c.quarantined || c.held.active || !dmaSafe())
            continue;   // no verified DMA shutdown: these descriptors must remain retained
        for (IOBufferMemoryDescriptor *b : c.chunk)
            if (b)
                b->release();
        c = VmCtx{};
    }
    for (HwVmid &h : hwv)
        h = HwVmid{};
    if (gpuLock) {
        IOLockFree(gpuLock);
        gpuLock = nullptr;
    }
    if (rlcLock) {
        IOLockFree(rlcLock);
        rlcLock = nullptr;
    }
    if (doorbellMap) {
        doorbellMap->release();
        doorbellMap = nullptr;
    }
    if (mmio) {
        mmio->release();
        mmio = nullptr;
    }
    if (pci) {
        pci->release();
        pci = nullptr;
    }
    if (smuLock) {
        IOLockFree(smuLock);
        smuLock = nullptr;
    }
    if (gfxLock) {
        IOLockFree(gfxLock);
        gfxLock = nullptr;
    }
    PMstop();
    IOService::stop(provider);
}

// A restart or power-off: the watchdog must not fire in the firmware of the next boot.
void PhxBringup::systemWillShutdown(IOOptionBits specifier) {
    gWdtSuspended = true;
    wdtStop("shutdown");
    IOService::systemWillShutdown(specifier);
}

IOReturn PhxBringup::setPowerState(unsigned long ordinal, IOService *whichDevice) {
    fltEvent(kFltEvPower, static_cast<uint32_t>(ordinal), 0, 0);
    if (ordinal == 0) {
        // no watchdog over a sleep: the image write and the firmware's resume path are not fed
        gWdtSuspended = true;
        wdtStop("sleep");
        // The GPU loses power in a system sleep (S4 here: no S3 on Phoenix laptops) and comes back in its power-on
        // state; the bring-up then runs again from user space and adopts the queues once more. Until that has happened
        // nothing may reach the hardware: a submission into the dead ring made its client wait out the ring-space
        // timeout and fail (loginwindow died in RenderBox one second after a wake, and WindowServer closed with it).
        // Let the GPU finish what it has, then hold new submissions in gpuSubmit().
        if (gpuLock)
            IOLockLock(gpuLock);
        isSleeping = true;
        faultMode = kFaultUnverified;   // orch-109: lost with the power; the next adoption verifies it again
        gVmFaultMode = 0;
        publishGpuStateLocked();
        if (gpuLock)
            IOLockUnlock(gpuLock);
        // GFX goes into the sleep powered up, with GFXOFF disallowed (isSleeping keeps gfxoffPolicy from allowing it
        // again): closing the lid with GFX powered down reset the machine before the hibernation image was written
        // (seen on a WUJIE15XA, luuumi-dev/nullarc#25).
        if (gfxLock) {
            GfxGuard awake(this);
        }
        if (gpuLock && gpuReady()) {
            for (int i = 0; i < 2000 && gpuRetired() < gSeq; i++)
                IOSleep(1);
            // This callback has not acknowledged power-down yet: completed closed
            // contexts can still obtain a real TLB ACK now. Never infer it on wake.
            for (uint32_t i = 0; i < kMaxCtx && reapQuarantined(true); i++) {}
            IOLockLock(gpuLock);
            retiredAtSleep = gpuRetiredLocked();
            suspended = true;
            // every adopted queue must be adopted again before submissions are released (adoptQueue)
            for (GpuQueue &q : gq)
                q.stale = q.ready;
            OSIncrementAtomic(&gGpuFreezes);
            publishGpuStateLocked();
            IOLockUnlock(gpuLock);
            IOLog("PhxBringup: sleep: submissions held at seq %llu (emitted %llu)\n",
                  static_cast<unsigned long long>(retiredAtSleep), static_cast<unsigned long long>(gSeq));
        }
    } else {
        pmResync = true;          // the SMU may have lost the driver table address and our limits
        if (gpuLock)
            IOLockLock(gpuLock);
        isSleeping = false;
        publishGpuStateLocked();
        if (gpuLock)
            IOLockWakeup(gpuLock, &resumeEvent, false);
        if (gpuLock)
            IOLockUnlock(gpuLock);
        gAliveNs = 0;             // re-armed only once user space says it is alive again after the wake
        gWdtSuspended = false;
        IOLog("PhxBringup: wake: %s\n", suspended ? "waiting for the bring-up to adopt the queues again" : "nothing held");
    }
    return IOPMAckImplied;
}

uint32_t PhxBringup::rreg(uint32_t reg) const {
    const unsigned f = fltBegin(reg, 1);
    const uint32_t v = reinterpret_cast<volatile uint32_t *>(mmio->getVirtualAddress())[reg];
    fltEnd(f);
    return v;
}

void PhxBringup::wreg(uint32_t reg, uint32_t value) const {
    const unsigned f = fltBegin(reg, 2);
    reinterpret_cast<volatile uint32_t *>(mmio->getVirtualAddress())[reg] = value;
    fltEnd(f);
}

// FB location (MC, 16 MiB units, FB_BASE bits 23:0) and the system physical address of the carve-out (FB_OFFSET << 24).
void PhxBringup::readFbLayout() {
    uint32_t base = rreg(PHX_MMMC_VM_FB_LOCATION_BASE) & 0x00FFFFFF;
    uint32_t top = rreg(PHX_MMMC_VM_FB_LOCATION_TOP) & 0x00FFFFFF;
    fbMcBase = static_cast<uint64_t>(base) << 24;
    fbSize = top >= base ? (static_cast<uint64_t>(top - base) + 1) << 24 : 0;
    fbPhys = static_cast<uint64_t>(rreg(PHX_MMMC_VM_FB_OFFSET)) << 24;
    setProperty("phx-fb-mc-base", fbMcBase, 64);
    setProperty("phx-fb-size", fbSize, 64);
    setProperty("phx-fb-phys", fbPhys, 64);
    // About This Mac / System Information name the GPU from the PCI device's "model" and size its memory from
    // "VRAM,totalMB"; without them the 780M read "Display, 15 MB" (the boot framebuffer)
    static const char kModel780[] = "AMD Radeon 780M";
    static const char kModel760[] = "AMD Radeon 760M";
    static const char kModel740[] = "AMD Radeon 740M";
    const char *model = kModel780;
    unsigned modelSize = sizeof(kModel780);
    if (topology) {
        if (topology->cu_active_number <= 4) {
            model = kModel740; modelSize = sizeof(kModel740);
        } else if (topology->cu_active_number <= 8) {
            model = kModel760; modelSize = sizeof(kModel760);
        }
    }
    if (OSData *m = OSData::withBytes(model, modelSize)) {
        pci->setProperty("model", m);
        m->release();
    }
    if (fbSize)
        pci->setProperty("VRAM,totalMB", fbSize >> 20, 32);
}

void PhxBringup::clearRing() {
    ringMc = ringOff = 0;
    cmdOff = cmdMc = fenceOff = fenceMc = 0;
    fenceCounter = 0;
    tmrOff = tmrMc = tmrSize = 0;
    fwBufOff = fwBufMc = fwBufSize = 0;
    tmrSetUp = false;
}

// Drain the host data path so the PSP sees our VRAM writes before we ring the doorbell (C2PMSG_67).
void PhxBringup::hdpFlush() const {
    if (hdpFlushDword)
        wreg(hdpFlushDword, 0);
    (void)rreg(0x0DE3);   // read-back barrier (GRBM_STATUS), as in the reference
}

// Read-only: count dwords from VRAM at byteOff, through the BAR0 aperture. Used by debug selector 102 to
// find the live console framebuffer and a free (all-zero) VRAM region for the PSP structures.
IOReturn PhxBringup::vramRead(uint32_t byteOff, uint32_t count, uint32_t *out) {
    if (!fbAper)
        return kIOReturnNotReady;
    if ((byteOff & 3) || (static_cast<uint64_t>(byteOff) + static_cast<uint64_t>(count) * 4) > fbAperLen)
        return kIOReturnBadArgument;
    volatile uint32_t *v = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + byteOff);
    for (uint32_t i = 0; i < count; i++)
        out[i] = v[i];
    return kIOReturnSuccess;
}

// Write one MMIO dword (bring-up experimentation; root + phxdebug only). Returns the readback.
IOReturn PhxBringup::writeReg(uint32_t reg, uint32_t value, uint32_t *readback) {
    if (!mmio)
        return kIOReturnNotReady;
    if ((static_cast<uint64_t>(reg) + 1) * 4 > mmio->getLength())
        return kIOReturnBadArgument;
    GfxGuard awake(this);
    wreg(reg, value);
    __asm__ __volatile__("mfence" ::: "memory");
    *readback = rreg(reg);
    return kIOReturnSuccess;
}

// Write one dword into VRAM at byteOff through the BAR0 aperture.
// op 1: allocate a physically contiguous buffer of a bytes (replaces any previous), out0 = physical address
// op 2: read dword at byte offset a -> out1;  op 3: write dword b at byte offset a;  op 4: free
IOReturn PhxBringup::sysMem(uint64_t op, uint64_t a, uint64_t b, uint64_t *out0, uint64_t *out1) {
    *out0 = *out1 = 0;
    if (op == 1) {
        if (sysBuf) {
            sysBuf->release();
            sysBuf = nullptr;
        }
        if (a == 0 || a > (64ull << 20))
            return kIOReturnBadArgument;
        sysBuf = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
            kernel_task, kIODirectionInOut | kIOMemoryPhysicallyContiguous, a, 0x00007FFFFFFFF000ull);
        if (!sysBuf)
            return kIOReturnNoMemory;
        bzero(sysBuf->getBytesNoCopy(), a);
        *out0 = sysBuf->getPhysicalAddress();
        *out1 = sysBuf->getLength();
        return kIOReturnSuccess;
    }
    if (!sysBuf)
        return kIOReturnNotReady;
    if (op == 4) {
        sysBuf->release();
        sysBuf = nullptr;
        return kIOReturnSuccess;
    }
    if ((a & 3) || a + 4 > sysBuf->getLength())
        return kIOReturnBadArgument;
    volatile uint32_t *p = reinterpret_cast<volatile uint32_t *>(static_cast<uint8_t *>(sysBuf->getBytesNoCopy()) + a);
    if (op == 2) {
        __asm__ __volatile__("clflush (%0)\n\tmfence" ::"r"(p) : "memory");
        *out1 = *p;
        *out0 = sysBuf->getPhysicalAddress();
        return kIOReturnSuccess;
    }
    if (op == 3) {
        *p = static_cast<uint32_t>(b);
        __asm__ __volatile__("clflush (%0)\n\tmfence" ::"r"(p) : "memory"); // GPU walker may not snoop CPU caches
        return kIOReturnSuccess;
    }
    return kIOReturnBadArgument;
}

// ---- E8: GPU execution ------------------------------------------------------------------------------------
// Everything here reproduces what tools/phxctl/mesboot.c proved on the 780M: VMID 8 with a 4-level table in
// system memory (PDE = next|VALID|SYSTEM|SNOOPED, no BFS/TF since gmc_v11 has translate_further off), invalidation on
// engine 17, and a RELEASE_MEM GL2 writeback after each IB (gfx_v11_0_ring_emit_fence).
// MTYPE (orch-114, B-54): system pages are NC (0), as amdgpu maps them (gmc_v11_0_map_mtype: DEFAULT and NC -> MTYPE_NC;
// UC -> MTYPE_UC). mesboot's scan had picked 4 (C_RW_S), a value amdgpu never uses on gfx11; the B-54 corruption (only
// byte 3, BGRA's alpha, of each word in one 64-byte line) fits partially dirty GPU cache lines written back late.
static constexpr uint32_t kFirstUserVmid = 8, kNumUserVmids = 8;   // VMIDs 8..15, lent to client contexts (vmBind)
static constexpr uint64_t kPteSysFlags = 0x77ull;                  // VALID SYSTEM SNOOPED EXEC READ WRITE, MTYPE NC (0)
static constexpr uint64_t kPteWrite = 1ull << 6;                  // left out of a mapping that did not ask for WRITEABLE
static constexpr uint64_t kPteMtypeMask = 7ull << 48;             // gfx10+ leaf MTYPE
static constexpr uint64_t kPteMtypeUc = 3ull << 48;               // a mapping that asked for MTYPE_UC (RADV: command buffers)
static constexpr uint64_t kPtAddrMask = 0x0000FFFFFFFFF000ull;
// GC registers (absolute dword index, GC base 0x1260): context n = context 0 + n (CNTL) / + 2n (address pairs),
// invalidation engine 17
static constexpr uint32_t kRegCtx0Cntl = 0x28E8, kRegCtx0BaseLo = 0x2953, kRegCtx0StartLo = 0x2973, kRegCtx0EndLo = 0x2993;
static constexpr uint32_t kRegInvEng17Req = 0x291C, kRegInvEng17Ack = 0x292E;
static constexpr uint32_t kInvAckReserved = 0xFFFE0000u;          // ENG17_ACK defines 15:0 per VMID and 16 SEMAPHORE only

static inline void flushLine(const volatile void *p) {
    __asm__ __volatile__("clflush (%0)" ::"r"(p) : "memory");
}

uint64_t *PhxBringup::ptTable(const VmCtx &c, uint64_t phys) const {
    for (uint32_t i = 0; i < kPtChunks && c.chunk[i]; i++)
        if (phys - c.chunkPhys[i] < kPtChunkBytes)
            return reinterpret_cast<uint64_t *>(static_cast<uint8_t *>(c.chunk[i]->getBytesNoCopy()) + (phys - c.chunkPhys[i]));
    return nullptr;
}

// The physical address of table i, allocating (zeroed, flushed) the chunk it lives in; 0 when that fails.
uint64_t PhxBringup::ptTablePhys(VmCtx &c, uint32_t i) {
    const uint32_t k = i / kPtChunkPages;
    if (k >= kPtChunks)
        return 0;
    if (!c.chunk[k]) {
        IOBufferMemoryDescriptor *b = IOBufferMemoryDescriptor::inTaskWithPhysicalMask(
            kernel_task, kIODirectionInOut | kIOMemoryPhysicallyContiguous, kPtChunkBytes, kPtAddrMask);
        if (!b)
            return 0;
        uint8_t *p = static_cast<uint8_t *>(b->getBytesNoCopy());
        bzero(p, kPtChunkBytes);
        for (uint32_t o = 0; o < kPtChunkBytes; o += 64)
            flushLine(p + o);
        c.chunk[k] = b;
        c.chunkPhys[k] = b->getPhysicalAddress();
    }
    return c.chunkPhys[k] + static_cast<uint64_t>(i % kPtChunkPages) * 4096;
}

uint32_t PhxBringup::vmWalk(uint32_t handle, uint64_t va, uint64_t out[4]) {
    out[0] = out[1] = out[2] = out[3] = 0;
    if (!gpuLock || !handle || handle > kMaxCtx)
        return 0;
    IOLockLock(gpuLock);
    uint32_t n = 0;
    const VmCtx &c = vm[handle - 1];
    if (c.chunk[0]) {
        uint64_t tbl = c.phys;
        for (int shift = 39; shift >= 12 && n < 4; shift -= 9) {
            const uint64_t *t = ptTable(c, tbl);
            if (!t)
                break;
            const uint64_t e = t[(va >> shift) & 511];
            out[n++] = e;
            if (!(e & 1))
                break;
            tbl = e & kPtAddrMask;
        }
        if (n && (out[n - 1] & 1)) {
            const uint64_t target = out[n - 1] & kPtAddrMask;
            for (uint32_t h = 0; h < kMaxCtx; h++)
                if (ptTable(vm[h], target))
                    n |= 0x100;
        }
    }
    IOLockUnlock(gpuLock);
    return n;
}

uint64_t *PhxBringup::vmPte(VmCtx &c, uint64_t va, bool alloc) {
    uint64_t tbl = c.phys;
    for (int shift = 39; shift >= 21; shift -= 9) {
        uint64_t *t = ptTable(c, tbl);
        if (!t)
            return nullptr;
        uint64_t *e = t + ((va >> shift) & 511);
        if (!(*e & 1)) {
            if (!alloc || c.used >= c.pages) {
                if (alloc)
                    OSIncrementAtomic(&gMemRefPt);
                return nullptr;
            }
            const uint64_t child = ptTablePhys(c, c.used);
            if (!child)
                return nullptr;
            c.used++;
            *e = child | 7;
            flushLine(e);
        }
        tbl = *e & kPtAddrMask;
    }
    uint64_t *t = ptTable(c, tbl);
    return t ? t + ((va >> 12) & 511) : nullptr;
}

// A timeout is not proof that DMA stopped. Keep all possibly reachable memory pinned and reject new work.
// Only a reboot clears this latch; queue adoption alone does not establish that old GPU accesses have drained.
void PhxBringup::failDma(uint32_t handle, const char *reason) {
    if (OSCompareAndSwap(0, 1, &gDmaUnsafe)) {
        fltEvent(kFltEvHang + 4, handle, 0, 0);
        IOLog("PhxBringup: DMA SAFETY STOP ctx %u: %s; memory retained until reboot\n", handle, reason);
    }
}

bool PhxBringup::vmFlushTlb(uint32_t vmid) {
    if (!dmaSafe())
        return false;
    GfxGuard awake(this);
    __asm__ __volatile__("mfence" ::: "memory");
    wreg(kRegInvEng17Req, 0x00F80000u | (1u << vmid));   // this VMID only, as gfxhub_v3_0_get_invalidate_req
    // Do not turn a normal, delayed ACK into a reboot-only stop after ~1 ms.
    // Count MMIO/recording overhead in the 100 ms deadline, not just IODelay calls.
    // gpuLock serializes requests; keep GFX awake and retain all memory on failure.
    const uint64_t start = fltNs();
    bool acknowledged;
    uint64_t elapsed;
    for (;;) {
        // B-62: a failed MMIO read returns all ones. Reserved bits set means no ACK was read: keep polling.
        const uint32_t ack = rreg(kRegInvEng17Ack);
        acknowledged = (ack & (1u << vmid)) && !(ack & kInvAckReserved);
        elapsed = fltNs() - start;
        if (acknowledged || elapsed >= static_cast<uint64_t>(kTlbTimeoutUs) * 1000)
            break;
        IODelay(1);
    }
    const SInt32 waitUs = static_cast<SInt32>(elapsed / 1000 > 0x7fffffffull ? 0x7fffffff : elapsed / 1000);
    if (waitUs > gTlbMaxUs)
        gTlbMaxUs = waitUs;
    if (acknowledged) {
        if (elapsed >= 1000000)
            OSIncrementAtomic(&gTlbSlowAcks);
        return true;
    }
    OSIncrementAtomic(&gTlbTimeouts);
    failDma(hwVmidCtx(vmid), "GPUVM invalidation timed out");
    return false;
}

// Takes a free context: empty tables (root only), no hardware VMID until its first submission. Returns its handle,
// 0 when all kMaxCtx are in use.
uint32_t PhxBringup::vmidAlloc() {
    if (!gpuReady() || !dmaSafe())
        return 0;
    IOLockLock(gpuLock);
    if (!dmaSafe()) {
        IOLockUnlock(gpuLock);
        return 0;
    }
    for (uint32_t i = 0; i < kMaxCtx; i++) {
        VmCtx &c = vm[i];
        if (c.busy || c.quarantined || c.held.active)
            continue;
        if (!c.chunk[0]) {
            c.phys = ptTablePhys(c, 0);
            if (!c.phys)
                break;
            c.pages = kPtChunks * kPtChunkPages;
        }
        c.used = 1;
        c.busy = true;
        c.quarantined = false;
        c.tlbDirty = false;
        c.hw = 0;
        IOLockUnlock(gpuLock);
        return i + 1;
    }
    IOLockUnlock(gpuLock);
    return 0;
}

// Points a hardware VMID at the context's tables for a submission (gpuLock held): the one it already has, a free one,
// or the least recently used one whose submissions the GPU has all finished. One attempt only:
// gpuSubmit drops gpuLock between retries so hang recovery can make the fences advance.
uint32_t PhxBringup::vmBind(uint32_t handle) {
    if (!dmaSafe() || suspended || isSleeping || !vmCtx(handle))
        return 0;
    VmCtx &c = vm[handle - 1];
    const uint64_t now = ++hwTick;
    if (c.hw) {
        // B-50: a MAP made while parked changed RAM only. Even if adoption retained this binding, no submission
        // may use it before the deferred invalidation is acknowledged. Failure leaves DMA stopped and memory held.
        if (c.tlbDirty) {
            if (!vmFlushTlb(c.hw))
                return 0;
            c.tlbDirty = false;
        }
        hwv[c.hw - kFirstUserVmid].lastUse = now;
        return c.hw;
    }
    int pick = -1;
    const uint64_t done = gpuRetiredLocked();
    uint64_t oldest = ~0ull;
    for (uint32_t i = 0; i < kNumUserVmids; i++) {
        if (hwv[i].ctx && (vm[hwv[i].ctx - 1].quarantined || vm[hwv[i].ctx - 1].held.active))
            continue;   // even a later fence must not recycle a quarantined binding
        if (!hwv[i].ctx) {
            pick = static_cast<int>(i);
            break;
        }
        if (hwv[i].lastSeq <= done && hwv[i].lastUse < oldest) {
            oldest = hwv[i].lastUse;
            pick = static_cast<int>(i);
        }
    }
    if (pick < 0)
        return 0;
    HwVmid &h = hwv[pick];
    if (h.ctx)
        vm[h.ctx - 1].hw = 0;
    h.ctx = handle;
    h.lastSeq = 0;
    h.lastUse = now;
    const uint32_t vmid = kFirstUserVmid + static_cast<uint32_t>(pick);
    c.hw = vmid;
    GfxGuard awake(this);
    wreg(kRegCtx0BaseLo + 2 * vmid, static_cast<uint32_t>(c.phys | 3));
    wreg(kRegCtx0BaseLo + 2 * vmid + 1, static_cast<uint32_t>(c.phys >> 32));
    wreg(kRegCtx0Cntl + vmid, 0x01fffe07);
    wreg(kRegCtx0StartLo + 2 * vmid, 0);
    wreg(kRegCtx0StartLo + 2 * vmid + 1, 0);
    wreg(kRegCtx0EndLo + 2 * vmid, 0xffffffff);
    wreg(kRegCtx0EndLo + 2 * vmid + 1, 0xf);
    if (!vmFlushTlb(vmid))
        return 0;
    c.tlbDirty = false;
    return vmid;
}

// Release only after both execution and invalidation have completed. On failure the context stays busy,
// so neither its hardware VMID nor its page tables can be reused while old accesses might still reach them.
bool PhxBringup::vmidFree(uint32_t handle, uint64_t lastSeq) {
    if (!gpuLock) {
        failDma(handle, "client closed without GPU serialization");
        return false;
    }
    // Check queue/power state under the same lock as the final proof. Do not poll
    // fence memory after sleep has frozen the queues or while they are unavailable.
    for (int i = 0; i < 2000; i++) {
        IOLockLock(gpuLock);
        const bool pending = vmCtx(handle) && dmaSafe() && !isSleeping && !suspended && gpuReadyLocked() &&
                             gpuRetiredLocked() < lastSeq;
        if (pending && i == 0)
            OSIncrementAtomic(&gMemCloseBusy);
        IOLockUnlock(gpuLock);
        if (!pending)
            break;
        IOSleep(1);
    }
    IOLockLock(gpuLock);
    if (handle && handle <= kMaxCtx && vm[handle - 1].quarantined) {
        IOLockUnlock(gpuLock);
        return false;
    }
    if (!vmCtx(handle)) {
        failDma(handle, "closing context lost its reservation");
        IOLockUnlock(gpuLock);
        return false;
    }
    VmCtx &c = vm[handle - 1];
    if (suspended || (isSleeping && !gpuReadyLocked())) {
        c.quarantined = true;   // no invalidation across an unverified power transition
        IOLockUnlock(gpuLock);
        return false;
    }
    if (!dmaSafe() || (lastSeq && !gpuReadyLocked())) {
        failDma(handle, "client closed with unavailable or unsafe GPU");
        IOLockUnlock(gpuLock);
        return false;
    }
    if (gpuRetiredLocked() < lastSeq) {
        // Pending work on a healthy queue is not a failed invalidation. The client
        // keeps every BO/import/zombie, and we retain unchanged tables and VMID.
        // Other clients may proceed once the shared queue makes progress.
        c.quarantined = true;
        IOLog("PhxBringup: closed ctx %u quarantined at seq %llu; other contexts remain enabled\n",
              handle, static_cast<unsigned long long>(lastSeq));
        IOLockUnlock(gpuLock);
        return false;
    }
    // Even during the sleep drain, this lock prevents the power callback from
    // freezing queues/acknowledging power-down until this verified close finishes.
    const bool cleared = clearVmLocked(c);
    IOLockUnlock(gpuLock);
    return cleared;
}

// gpuLock held; caller has proved retirement while the GPU is powered and usable.
// A failed ACK leaves the context and every descriptor reserved, even though its
// CPU page tables have already been cleared. No new owner may reuse the VMID.
bool PhxBringup::clearVmLocked(VmCtx &c) {
    for (uint32_t k = 0; k < kPtChunks && c.chunk[k] && k * kPtChunkPages < c.used; k++) {
        const uint32_t n = c.used - k * kPtChunkPages < kPtChunkPages ? c.used - k * kPtChunkPages : kPtChunkPages;
        uint8_t *p = static_cast<uint8_t *>(c.chunk[k]->getBytesNoCopy());
        bzero(p, static_cast<size_t>(n) * 4096);
        for (uint32_t o = 0; o < n * 4096u; o += 64)
            flushLine(p + o);
    }
    if (c.hw) {
        if (!vmFlushTlb(c.hw))
            return false;
        hwv[c.hw - kFirstUserVmid].ctx = 0;
        c.hw = 0;
    }
    c.used = 1;
    c.busy = false;
    c.quarantined = false;
    c.tlbDirty = false;
    return true;
}

bool PhxBringup::holdVmMemory(uint32_t handle, uint64_t lastSeq, int pid,
                              PhxBo *&bos, PhxZombie *&zombies, uint32_t &nZombies) {
    if (!gpuLock)
        return false;
    IOLockLock(gpuLock);
    if (!handle || handle > kMaxCtx || !vm[handle - 1].busy || vm[handle - 1].held.active) {
        failDma(handle, "invalid quarantine ownership transfer");
        IOLockUnlock(gpuLock);
        return false;
    }
    VmCtx &c = vm[handle - 1];
    c.quarantined = true;
    c.held = PhxHeldMemory{bos, zombies, nZombies, lastSeq, pid, true};
    bos = nullptr;
    zombies = nullptr;
    nZombies = 0;
    OSIncrementAtomic(&gMemQuarantined);
    OSIncrementAtomic(&gMemQuarantineTotal);
    fltEvent(kFltEvHang + 5, handle, lastSeq, c.hw);
    IOLockUnlock(gpuLock);
    return true;
}

// One context per tick bounds cleanup work. The sleep callback may repeat this
// while hardware is still powered, before acknowledging power-down. A wake,
// queue adoption, or late fence value after suspend never authorizes reclamation.
bool PhxBringup::reapQuarantined(bool preparingSleep) {
    if (!gpuLock)
        return false;
    PhxHeldMemory held{};
    uint32_t handle = 0;
    IOLockLock(gpuLock);
    if (!dmaSafe() || !gpuReadyLocked() || suspended || (isSleeping && !preparingSleep)) {
        IOLockUnlock(gpuLock);
        return false;
    }
    // Avoid a BAR read on the normal tick when there is no ownership to reclaim.
    for (uint32_t i = 0; i < kMaxCtx; i++) {
        VmCtx &c = vm[i];
        if (!c.held.active)
            continue;
        if (!c.busy || !c.quarantined) {
            failDma(i + 1, "quarantine context lost its reservation");
            break;
        }
        if (gpuRetiredLocked() < c.held.lastSeq)
            continue;
        if (!clearVmLocked(c))
            break;
        held = c.held;
        c.held = PhxHeldMemory{};
        handle = i + 1;
        break;
    }
    IOLockUnlock(gpuLock);
    if (!held.active)
        return false;
    releaseHeldMemory(held);
    OSDecrementAtomic(&gMemQuarantined);
    OSIncrementAtomic(&gMemReclaimed);
    fltEvent(kFltEvHang + 6, handle, held.lastSeq, static_cast<uint64_t>(held.pid));
    IOLog("PhxBringup: reclaimed closed ctx %u pid %d after seq %llu and TLB ACK\n",
          handle, held.pid, static_cast<unsigned long long>(held.lastSeq));
    return true;
}

bool PhxBringup::hasQuarantinedVm() const {
    for (const VmCtx &c : vm)
        if (c.quarantined || c.held.active)
            return true;
    return false;
}

IOReturn PhxBringup::adoptQueue(const uint64_t in[6]) {
    if (!dmaSafe())
        return kIOReturnNotReady;
    if (!fbAper || !doorbellMap || !mmio || !fbMcBase || !gpuLock)
        return kIOReturnNotReady;
    // in[5] = fence offset | queue index (0 compute, 1 gfx): the fence is 8-byte aligned, so bit 0 is free
    const uint64_t ringOff = in[0], ringDw = in[1], wbOff = in[2], dbByte = in[3], wptr = in[4], fenceOff = in[5] & ~1ull;
    const uint32_t qi = static_cast<uint32_t>(in[5] & 1);
    fltEvent(kFltEvAdopt, qi, ringOff, wptr);
    if (ringDw < 256 || ringDw > 65536 || (ringDw & (ringDw - 1)) || (ringOff & 0xFF) ||
        ringOff + ringDw * 4 > fbAperLen || (wbOff & 7) || wbOff + 32 > fbAperLen || (fenceOff & 7) ||
        fenceOff + 8 > fbAperLen || (dbByte & 7) || dbByte + 8 > doorbellMap->getLength())
        return kIOReturnBadArgument;
    IOLockLock(gpuLock);
    if (!dmaSafe() || hasQuarantinedVm()) {
        IOLockUnlock(gpuLock);
        return kIOReturnNotReady;
    }
    GpuQueue &q = gq[qi];
    bzero(&q, sizeof(q));
    // A queue is adopted at boot and again after a wake from hibernation, when the GPU has been through a power cycle
    // and the bring-up ran a second time. The page tables of every client context are system memory and came back with
    // the hibernation image, but the page-table base registers of the hardware VMIDs did not: forget the bindings, so
    // the next submission of each context programs its VMID again (vmBind) instead of running on an unmapped one.
    if (qi == 0) {
        uint32_t n = 0;
        for (uint32_t i = 0; i < kMaxCtx; i++)
            if (vm[i].hw) { vm[i].hw = 0; n++; }
        for (uint32_t i = 0; i < kNumUserVmids; i++) { hwv[i].ctx = 0; hwv[i].lastSeq = 0; }
        if (n)
            IOLog("PhxBringup: re-adoption: %u VMID binding(s) dropped\n", n);
        // A fresh bring-up also starts the PMFW with GFXOFF disallowed and the RLC with power gating off
        // (RLC_PG_CNTL is back at its reset value): let gfxoffPolicy arm both again instead of believing they are on.
        if (gfxLock) {
            IOLockLock(gfxLock);
            gfxOffAllowed = false;
            IOLockUnlock(gfxLock);
        }
        gfxPgOn = false;
        vmFaultSetup();
    }
    q.gfx = qi == 1;
    q.ringOff = static_cast<uint32_t>(ringOff);
    q.ringDw = static_cast<uint32_t>(ringDw);
    q.wbOff = static_cast<uint32_t>(wbOff);
    q.fenceOff = static_cast<uint32_t>(fenceOff);
    q.dbByte = dbByte;
    q.wptr = q.doneEnd = wptr;
    q.validFence = gSeq;   // the value written to the fence below
    volatile uint32_t *fence = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + fenceOff);
    fence[0] = static_cast<uint32_t>(gSeq);
    fence[1] = static_cast<uint32_t>(gSeq >> 32);
    hdpFlush();
    q.ready = true;
    // Released only once every queue frozen by the sleep has been adopted again: the gfx queue used to release
    // them alone, leaving the compute queue's pre-sleep ring and fence in use when its adoption was missing.
    if (suspended && !gq[0].stale && !gq[1].stale) {   // the GPU is whole again
        suspended = false;
        OSIncrementAtomic(&gGpuResumes);
        IOLockWakeup(gpuLock, &resumeEvent, false);
        IOLog("PhxBringup: resume: submissions released\n");
    }
    publishGpuStateLocked();
    IOLockUnlock(gpuLock);
    IOLog("PhxBringup: adopted %s queue ring=+0x%llx (%llu dw) wptr=%llu doorbell=+0x%llx\n",
          qi ? "gfx" : "compute", ringOff, ringDw, wptr, dbByte);
    return kIOReturnSuccess;
}

// PhxAccel (the NullMoth accelerator in its AMD configuration) starts only on a GPU marked as driven; matching is
// re-run so the accelerator personality, refused at boot, is offered the device again.
IOReturn PhxBringup::claimAccel() {
    if (!pci || !gpuReady())
        return kIOReturnNotReady;
    pci->setProperty("nmxgpu-claimed", kOSBooleanTrue);
    pci->registerService();
    IOLog("PhxBringup: GPU claimed for PhxAccel, matching re-run\n");
    return kIOReturnSuccess;
}

IOReturn PhxBringup::vmMap(uint32_t handle, uint64_t va, IOMemoryDescriptor *md, uint64_t off, uint64_t size, uint32_t pageFlags) {
    if (!vmCtx(handle))
        return kIOReturnNotReady;
    VmCtx &c = vm[handle - 1];
    IOReturn r = kIOReturnSuccess;
    IOLockLock(gpuLock);
    if (!dmaSafe()) {
        IOLockUnlock(gpuLock);
        return kIOReturnNotReady;
    }
    uint64_t flags = kPteSysFlags;
    if (!(pageFlags & PHX_AMDGPU_VM_PAGE_WRITEABLE))
        flags &= ~kPteWrite;
    if ((pageFlags & PHX_AMDGPU_VM_MTYPE_MASK) == PHX_AMDGPU_VM_MTYPE_UC)
        flags = (flags & ~kPteMtypeMask) | kPteMtypeUc;
    uint64_t mapped = 0;
    for (uint64_t p = 0; p < size; p += 4096) {
        IOByteCount segLen = 0;
        const addr64_t pa = md->getPhysicalSegment(off + p, &segLen, kIOMemoryMapperNone);
        uint64_t *pte = pa ? vmPte(c, va + p, true) : nullptr;
        if (!pte) {
            r = pa ? kIOReturnNoMemory : kIOReturnVMError;
            break;
        }
        *pte = (pa & kPtAddrMask) | flags;
        flushLine(pte);
        mapped += 4096;
    }
    if (r != kIOReturnSuccess) {
        // The caller discards a failed map. Remove its partial prefix before that BO can be freed.
        for (uint64_t p = 0; p < mapped; p += 4096) {
            uint64_t *pte = vmPte(c, va + p, false);
            if (pte) { *pte = 0; flushLine(pte); }
        }
    }
    // B-50: WindowServer may MAP before wake adoption. PTEs (including a failed MAP's rollback) are system RAM,
    // but the TLB is off limits while parked. Keep the flush pending through adoption; vmBind must ACK it before
    // gpuSubmit publishes work, whether the old binding survived or a new hardware VMID is assigned.
    c.tlbDirty = true;
    if (c.hw && !isSleeping && !suspended) {
        if (vmFlushTlb(c.hw))
            c.tlbDirty = false;
        else
            r = kIOReturnTimeout;
    }
    IOLockUnlock(gpuLock);
    return r;
}

IOReturn PhxBringup::vmUnmap(uint32_t handle, uint64_t va, uint64_t size) {
    if (!vmCtx(handle))
        return kIOReturnNotReady;
    VmCtx &c = vm[handle - 1];
    IOLockLock(gpuLock);
    // Codex, b63 review: in or entering a sleep the TLB invalidation would reach a GPU that is powered down (or about
    // to be); the entries and the pages behind them stay until the queues are adopted again after the wake.
    if (!dmaSafe() || suspended || isSleeping) {
        IOLockUnlock(gpuLock);
        return kIOReturnNotReady;
    }
    for (uint64_t p = 0; p < size; p += 4096) {
        uint64_t *pte = vmPte(c, va + p, false);
        if (pte) {
            *pte = 0;
            flushLine(pte);
        }
    }
    const bool flushed = !c.hw || vmFlushTlb(c.hw);
    if (c.hw && flushed)
        c.tlbDirty = false;   // also covers any earlier MAP deferred while parked
    IOLockUnlock(gpuLock);
    return flushed ? kIOReturnSuccess : kIOReturnTimeout;
}

void PhxBringup::ringPut(GpuQueue &q, uint32_t idx, uint32_t value) {
    const uint64_t slot = (q.wptr + idx) & (q.ringDw - 1);
    *reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + q.ringOff + slot * 4) = value;
}

// gpuLock held. B-54: the value read through BAR0 decides what is retired, and so which pages and VMIDs are reused.
// RELEASE_MEM writes only this queue's own sequences, in order: anything but the last accepted value or a later
// pending submission of this queue is refused and counted, and the last accepted value stands.
uint64_t PhxBringup::queueFence(const GpuQueue &q, uint32_t reader) const {
    const unsigned record = fltBegin(q.fenceOff, 4);
    const volatile uint32_t *f = reinterpret_cast<const volatile uint32_t *>(fbAper->getVirtualAddress() + q.fenceOff);
    const uint64_t seq = static_cast<uint64_t>(f[0]) | (static_cast<uint64_t>(f[1]) << 32);
    fltEnd(record);
    if (seq == q.validFence)
        return seq;
    if (seq > q.validFence) {
        const uint32_t tail = q.tail;
        for (uint32_t i = q.head; i != tail; i++)
            if (q.fseq[i & 63] == seq) {
                q.validFence = seq;
                return seq;
            }
    }
    OSIncrementAtomic(&gFenceRejects);
    const uint32_t qi = static_cast<uint32_t>(&q - gq);
    if (gFenceRejectLogged[qi] < kFenceRejectEvents) {
        gFenceRejectLogged[qi]++;
        fltEvent(kFltEvFenceReject, qi | (reader << 8), seq, q.validFence);
    }
    return q.validFence;
}

// Everything up to the returned sequence has finished: the oldest submission still running on any queue, minus one.
uint64_t PhxBringup::gpuRetired() const {
    if (!gpuLock)
        return 0;
    IOLockLock(gpuLock);
    const uint64_t retired = gpuRetiredLocked();
    IOLockUnlock(gpuLock);
    return retired;
}

// gSeq, both queues' histories and the suspended snapshot must belong to the same
// publication. gpuSubmit assigns a sequence before it appends its history entry.
uint64_t PhxBringup::gpuRetiredLocked() const {
    if (suspended)
        return retiredAtSleep;   // the fences are in VRAM, which is gone until the queues are adopted again
    uint64_t r = gSeq;
    for (const GpuQueue &q : gq) {
        if (!q.ready)
            continue;
        const uint64_t done = queueFence(q, kFenceRetire);
        const uint32_t tail = q.tail;
        for (uint32_t i = q.head; i != tail; i++) {
            if (q.fseq[i & 63] > done) {
                if (q.fseq[i & 63] - 1 < r)
                    r = q.fseq[i & 63] - 1;
                break;
            }
        }
    }
    return r;
}

// orch-115 (roadmap 1b): amdgpu's gfx_v11_0_emit_mem_sync, put before a job's IBs when its first IB asks for
// AMDGPU_IB_FLAG_EMIT_MEM_SYNC (amdgpu_ib.c): ACQUIRE_MEM over the whole range, GCR_CNTL GL2_INV | GL2_WB | GLM_INV |
// GLM_WB | GL1_INV | GLV_INV | GLK_INV | GLI_INV (bits 14, 15, 5, 4, 9, 8, 7, 0; mesboot ran 0xC000 = GL2_INV | GL2_WB).
IOReturn PhxBringup::gpuSubmit(uint32_t handle, bool gfx, const uint64_t *ibVa, const uint32_t *ibDw, uint32_t n, uint64_t *seqOut,
                               bool memSync) {
    static constexpr uint32_t kAcquireMemGcr = 0x0000C3B1u, kMemSyncDw = 8;
    if (!gpuLock)
        return kIOReturnNotReady;
    const uint32_t need = n * 4 + 8 + (memSync ? kMemSyncDw : 0);
    IOLockLock(gpuLock);
    uint64_t waitStart = fltNs();
    GpuQueue *qp = nullptr;
    uint32_t vmid = 0;
    bool waited = false;   // counted once per submission in debug.phx_submit_waits
    uint64_t seenDone = 0; // the selected queue's completed fence, for the flight record
    // A single two-second elapsed-time budget covers both ring/history and VMID pressure.
    // No polling delay holds gpuLock: recovery/reclamation must be able to advance those fences.
    for (;;) {
        while ((suspended || isSleeping) && dmaSafe()) {
            IOLockSleep(gpuLock, &resumeEvent, THREAD_UNINT);
            waitStart = fltNs();   // power suspension is not queue backpressure
        }
        if (!dmaSafe() || !vmCtx(handle)) {
            IOLockUnlock(gpuLock);
            return kIOReturnNotReady;
        }
        // orch-109/110: no work unless the fault setup is verified and its registers still hold it, read here under
        // gpuLock: a fault could otherwise write to a page we do not own. A lost setup is re-applied by the tick.
        if (!faultModeVerified() || !faultRegsHold()) {
            if (faultModeVerified())
                faultLostLocked();
            IOLockUnlock(gpuLock);
            OSIncrementAtomic(&gVmFaultRefused);
            return kIOReturnNotReady;
        }
        // Re-select after every unlocked wait; adoption/power/context state may have changed.
        qp = gfx ? (gq[1].ready ? &gq[1] : &gq[0]) : (gq[0].ready ? &gq[0] : &gq[1]);
        GpuQueue &q = *qp;
        if (!q.ready) {
            IOLockUnlock(gpuLock);
            return kIOReturnNotReady;
        }
        if (need + 16 > q.ringDw) {
            IOLockUnlock(gpuLock);
            return kIOReturnBadArgument;
        }
        const uint64_t done = queueFence(q, kFenceSubmit);
        seenDone = done;
        while (q.head != q.tail && q.fseq[q.head & 63] <= done) {
            q.doneEnd = q.fend[q.head & 63];
            q.head++;
        }
        if (q.tail - q.head < 63 && q.wptr + need - q.doneEnd <= q.ringDw - 16) {
            vmid = vmBind(handle);
            if (vmid)
                break;
            if (!dmaSafe()) {
                IOLockUnlock(gpuLock);
                return kIOReturnNotReady;
            }
        }
        if (fltNs() - waitStart >= 2000000000ull) {
            OSIncrementAtomic(&gSubmitBusy);
            IOLockUnlock(gpuLock);
            return kIOReturnBusy;
        }
        if (!waited) {
            waited = true;
            OSIncrementAtomic(&gSubmitWaits);
        }
        IOLockUnlock(gpuLock);
        IOSleep(1);
        IOLockLock(gpuLock);
    }
    GpuQueue &q = *qp;   // ring capacity and VMID remain reserved under this lock through doorbell publication
    // One scope for the packet batch, not a barrier/recorder write per dword.
    const unsigned ringRecord = fltBegin(q.ringOff, 5);
    uint32_t k = 0;
    if (memSync) {
        ringPut(q, k++, 0xC0065800);                               // ACQUIRE_MEM (gfx_v11_0_emit_mem_sync)
        ringPut(q, k++, 0);                                        // CP_COHER_CNTL
        ringPut(q, k++, 0xFFFFFFFF);                               // CP_COHER_SIZE
        ringPut(q, k++, 0x00FFFFFF);                               // CP_COHER_SIZE_HI
        ringPut(q, k++, 0);                                        // CP_COHER_BASE
        ringPut(q, k++, 0);                                        // CP_COHER_BASE_HI
        ringPut(q, k++, 0x0000000A);                               // POLL_INTERVAL
        ringPut(q, k++, kAcquireMemGcr);                           // GCR_CNTL
    }
    for (uint32_t i = 0; i < n; i++) {
        ringPut(q, k++, 0xC0023F00);                               // INDIRECT_BUFFER
        // the CP wants the canonical (sign-extended) address: an upper-half IB (bit 47, where RADV puts them) with a
        // bare 16-bit high word silently wedges the queue
        const uint64_t cva = (ibVa[i] & (1ull << 47)) ? (ibVa[i] | 0xFFFF000000000000ull) : ibVa[i];
        ringPut(q, k++, static_cast<uint32_t>(cva) & ~3u);
        ringPut(q, k++, static_cast<uint32_t>(cva >> 32));
        // size | VMID, plus VALID on compute (gfx_v11_0_ring_emit_ib_compute; the gfx variant has no VALID bit)
        ringPut(q, k++, ibDw[i] | (q.gfx ? 0u : (1u << 23)) | (vmid << 24));
    }
    const uint64_t seq = ++gSeq;
    hwv[vmid - kFirstUserVmid].lastSeq = seq;
    const uint64_t fenceMc = fbMcBase + q.fenceOff;
    ringPut(q, k++, 0xC0064900);                                   // RELEASE_MEM, as gfx_v11_0_ring_emit_fence
    ringPut(q, k++, 0x06603514);                                   // GCR SEQ|GL2_WB|GLM_INV|GLM_WB, CP 3, CACHE_FLUSH_AND_INV_TS, idx 5
    ringPut(q, k++, 0x40000000);                                   // DATA_SEL 2 (64-bit), no interrupt
    ringPut(q, k++, static_cast<uint32_t>(fenceMc));
    ringPut(q, k++, static_cast<uint32_t>(fenceMc >> 32));
    ringPut(q, k++, static_cast<uint32_t>(seq));
    ringPut(q, k++, static_cast<uint32_t>(seq >> 32));
    ringPut(q, k++, 0);
    fltEnd(ringRecord);
    q.wptr += k;
    q.fseq[q.tail & 63] = seq;
    q.fend[q.tail & 63] = q.wptr;
    q.fvmid[q.tail & 63] = vmid;
    __asm__ __volatile__("" ::: "memory");
    q.tail = q.tail + 1;
    // BAR0 is write-combined: drain the WC buffers so the packets are in VRAM before the CP is told about them
    __asm__ __volatile__("sfence" ::: "memory");
    const unsigned ringReadRecord = fltBegin(q.ringOff, 4);
    (void)*reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + q.ringOff);
    fltEnd(ringReadRecord);
    hdpFlush();
    const unsigned wbWriteRecord = fltBegin(q.wbOff + 16, 5);
    volatile uint32_t *wb = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + q.wbOff + 16);
    wb[0] = static_cast<uint32_t>(q.wptr);
    wb[1] = static_cast<uint32_t>(q.wptr >> 32);
    __asm__ __volatile__("sfence" ::: "memory");
    fltEnd(wbWriteRecord);
    const unsigned wbReadRecord = fltBegin(q.wbOff + 16, 4);
    (void)wb[0];
    fltEnd(wbReadRecord);
    hdpFlush();
    __asm__ __volatile__("mfence" ::: "memory");
    const unsigned doorbellRecord = fltBegin(static_cast<uint32_t>(q.dbByte), 6);
    *reinterpret_cast<volatile uint64_t *>(doorbellMap->getVirtualAddress() + q.dbByte) = q.wptr;
    fltEnd(doorbellRecord);
    IOLockUnlock(gpuLock);
    *seqOut = seq;
    fltEvent(kFltEvSubmit, handle, seq, (seenDone << 1) | (gfx ? 1u : 0u));
    return kIOReturnSuccess;
}

// Every 500 ms: a queue with unfinished work whose fence has not moved for debug.phx_hang_ms has the waves of its oldest
// unfinished submission killed, the CP then finishes that submission as if it had ended and the queue moves on.
void PhxBringup::hangTick(thread_call_param_t self, thread_call_param_t) {
    PhxBringup *me = static_cast<PhxBringup *>(self);
    fltHeartbeat();
    wdtTick();
    {
        static unsigned kt = 0;
        if ((++kt & 3) == 0)
            ktextCheck();
    }
    me->vmFaultVerify();
    me->vmFaultCheck();
    me->lateTrapSweep(false);
    me->hangCheck();
    me->reapQuarantined();
    if (me->hangStop)
        return;
    uint64_t d;
    clock_interval_to_deadline(500, kMillisecondScale, &d);
    thread_call_enter_delayed(me->hangCall, d);
}

void PhxBringup::hangCheck() {
    const int limitMs = gHangMs;
    if (limitMs <= 0 || !mmio || !gpuLock)
        return;
    IOLockLock(gpuLock);
    if (suspended || isSleeping || !dmaSafe()) {
        IOLockUnlock(gpuLock);
        return;
    }
    uint64_t limit, now = mach_absolute_time();
    nanoseconds_to_absolutetime(static_cast<uint64_t>(limitMs) * 1000000ull, &limit);
    for (GpuQueue &q : gq) {
        if (!q.ready)
            continue;
        const uint64_t done = queueFence(q, kFenceHangCheck);
        fltProgress(q.gfx ? 1 : 0, done, gSeq);
        const uint32_t tail = q.tail;
        uint32_t oldest = 0;
        bool found = false;
        for (uint32_t i = q.head; i != tail && !found; i++)
            if (q.fseq[i & 63] > done) {
                oldest = i & 63;
                found = true;
            }
        if (!found || done != q.lastDone) {   // idle, or moving: the clock restarts
            q.lastDone = done;
            q.lastProgress = now;
            continue;
        }
        if (now - q.lastProgress < limit)
            continue;
        if (q.killedSeq != q.fseq[oldest]) {
            killWaves(q.fvmid[oldest], false);
            q.killedSeq = q.fseq[oldest];
            q.killedAll = false;
            q.lastProgress = now;
            fltEvent(kFltEvHang, q.fvmid[oldest], q.fseq[oldest], q.gfx);
            IOLog("PhxBringup: %s queue stuck %d ms at seq %llu: killed the waves of VMID %u\n", q.gfx ? "gfx" : "compute",
                  limitMs, static_cast<unsigned long long>(q.fseq[oldest]), q.fvmid[oldest]);
        } else if (!q.killedAll && now - q.lastProgress >= limit / 2) {
            killWaves(0, true);
            q.killedAll = true;
            IOLog("PhxBringup: %s queue still stuck at seq %llu: killed every wave\n", q.gfx ? "gfx" : "compute",
                  static_cast<unsigned long long>(q.fseq[oldest]));
        }
    }
    IOLockUnlock(gpuLock);
}

// gfx_v11_0_ring_soft_recovery: SQ_CMD kill (CMD 3) broadcast (MODE 1), limited to one VMID unless `all`, inside RLC
// safe mode
void PhxBringup::killWaves(uint32_t vmid, bool all) {
    fltEvent(kFltEvKill, vmid, all, 0);
    GfxGuard awake(this);
    rlcSafeMode(true);
    wreg(kRegSqCmd, 0x13u | (all ? 0u : (0x80u | (vmid & 0xfu) << 28)));
    rlcSafeMode(false);
    OSIncrementAtomic(&gHangKills);
}

// gfx_v11_0_set_safe_mode / gfx_v11_0_unset_safe_mode; rlcLock is held from enter to exit
void PhxBringup::rlcSafeMode(bool enter) const {
    if (enter) {
        if (rlcLock)
            IOLockLock(rlcLock);
        wreg(kRegRlcSafeMode, 0x3);                    // CMD | MESSAGE 1: enter
        for (int i = 0; i < 1000 && (rreg(kRegRlcSafeMode) & 1); i++)
            IODelay(1);
    } else {
        wreg(kRegRlcSafeMode, 0x1);                    // CMD, MESSAGE 0: exit
        if (rlcLock)
            IOLockUnlock(rlcLock);
    }
}

IOReturn PhxBringup::doorbellWrite(uint64_t byteOff, uint64_t value) {
    if (!doorbellMap)
        return kIOReturnNotReady;
    if ((byteOff & 7) || byteOff + 8 > doorbellMap->getLength())
        return kIOReturnBadArgument;
    *reinterpret_cast<volatile uint64_t *>(doorbellMap->getVirtualAddress() + byteOff) = value;
    return kIOReturnSuccess;
}

IOReturn PhxBringup::vramWrite(uint32_t byteOff, uint32_t value) {
    if (!fbAper)
        return kIOReturnNotReady;
    if ((byteOff & 3) || static_cast<uint64_t>(byteOff) + 4 > fbAperLen)
        return kIOReturnBadArgument;
    *reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + byteOff) = value;
    __asm__ __volatile__("sfence" ::: "memory");
    return kIOReturnSuccess;
}

// psp_wait_for(C2PMSG_64, MBOX_TOS_RESP_FLAG, MBOX_TOS_RESP_MASK): response flag set and status 0.
bool PhxBringup::pspWaitTos(uint32_t timeoutMs) const {
    for (uint32_t i = 0; i < timeoutMs * 10; i++) {
        if ((rreg(PHX_PSP_C2PMSG_64) & PHX_MBOX_TOS_MASK) == PHX_MBOX_TOS_READY)
            return true;
        IODelay(100);
    }
    return false;
}

// Debug selector 101: create / destroy the PSP 13.0.4 KM ring the way Linux psp_v13_0_ring_create / _stop and
// Cobalt64 psp_v14_0.cpp do. The ring lives in VRAM at carveOffset; the CPU writes it through the BAR0
// framebuffer aperture, which is MMIO above system RAM — so the PSP sees the bytes and the macOS heap is never
// touched. The MC address handed to the PSP is fbMcBase + carveOffset.
IOReturn PhxBringup::pspRing(uint32_t op, uint64_t carveOffset, uint64_t out[4]) {
    if (!mmio || !fbAper || !fbMcBase)
        return kIOReturnNotReady;
    IOReturn r = kIOReturnSuccess;
    IOLockLock(smuLock);
    if (op == 1) {
        if (ringMc) {
            r = kIOReturnExclusiveAccess;   // a ring is already live; destroy it first
        } else if ((carveOffset & 0xFFF) || carveOffset + PHX_PSP_FENCE_REL + 0x1000 > PHX_VRAM_TMR_OFF ||
                   PHX_VRAM_FWBUF_OFF + PHX_VRAM_FWBUF_SIZE > fbAperLen ||
                   (carveOffset <= PHX_VRAM_SMU_TABLE_OFF &&
                    PHX_VRAM_SMU_TABLE_OFF < carveOffset + PHX_PSP_FENCE_REL + 0x1000)) {
            // ring+cmd+fence must sit below the TMR and clear of the SMU table page; fw_buf must fit the aperture
            r = kIOReturnBadArgument;
        } else {
            volatile uint32_t *ring = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + carveOffset);
            uint32_t nonzero = 0;
            for (uint32_t i = 0; i < PHX_PSP_RING_BUF_SIZE / 4; i++)
                nonzero |= ring[i];
            out[2] = nonzero == 0;           // report whether the VRAM region was already clear (informational)
            for (uint32_t i = 0; i < PHX_PSP_RING_BUF_SIZE / 4; i++)
                ring[i] = 0;                 // zero the ring buffer (Linux memsets ring_mem; safe via BAR0)
            if (!pspWaitTos(2000)) {
                r = kIOReturnNotReady;       // SOS not ready to accept the ring
            } else {
                ringMc = fbMcBase + carveOffset;
                wreg(PHX_PSP_C2PMSG_69, static_cast<uint32_t>(ringMc));
                wreg(PHX_PSP_C2PMSG_70, static_cast<uint32_t>(ringMc >> 32));
                wreg(PHX_PSP_C2PMSG_71, PHX_PSP_RING_SIZE);
                wreg(PHX_PSP_C2PMSG_64, PHX_PSP_RING_TYPE_KM << 16);
                IOSleep(20);
                if (!pspWaitTos(2000)) {
                    r = kIOReturnTimeout;    // raw C2PMSG_64 (with PSP status in bits 15:0) returned in out[0]
                    ringMc = 0;              // not established: allow destroy + retry
                } else {
                    // Ring is live. Lay the GPCOM command + fence buffers just above it and zero them,
                    // then reset the doorbell so wptr agrees with our slot 0 (Linux psp_v13_0_ring_create).
                    ringOff = carveOffset;
                    cmdOff = carveOffset + PHX_PSP_CMD_REL;
                    fenceOff = carveOffset + PHX_PSP_FENCE_REL;
                    cmdMc = fbMcBase + cmdOff;
                    fenceMc = fbMcBase + fenceOff;
                    fenceCounter = 0;
                    tmrOff = PHX_VRAM_TMR_OFF;
                    tmrMc = fbMcBase + tmrOff;
                    tmrSize = 0;
                    tmrSetUp = false;
                    fwBufOff = PHX_VRAM_FWBUF_OFF;
                    fwBufMc = fbMcBase + fwBufOff;
                    fwBufSize = PHX_VRAM_FWBUF_SIZE;
                    volatile uint32_t *cmd = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + cmdOff);
                    volatile uint32_t *fen = reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + fenceOff);
                    for (uint32_t i = 0; i < 0x1000 / 4; i++) {
                        cmd[i] = 0;
                        fen[i] = 0;
                    }
                    wreg(PHX_PSP_C2PMSG_67, 0);
                }
            }
        }
    } else if (op == 2) {
        wreg(PHX_PSP_C2PMSG_64, PHX_GFX_CTRL_CMD_ID_DESTROY_RINGS);
        IOSleep(20);
        if (!pspWaitTos(2000))
            r = kIOReturnTimeout;
        clearRing();
    } else if (op != 3) {
        r = kIOReturnBadArgument;
    }
    out[0] = rreg(PHX_PSP_C2PMSG_64);
    out[1] = ringMc;
    out[3] = rreg(PHX_PSP_C2PMSG_67);
    IOLockUnlock(smuLock);
    return r;
}

// Core GPCOM submit (caller holds smuLock and a ring exists): write a prepared command — cmd_id plus up to
// nWords union dwords at +28 — into the VRAM command buffer, ring the doorbell, wait for the PSP's fence and
// read the response. Ports Linux psp_cmd_submit_buf / Cobalt64 psp_ring_cmd_submit.
IOReturn PhxBringup::pspRunCmd(uint32_t cmdId, const uint32_t *unionWords, uint32_t nWords, uint64_t out[4]) {
    volatile uint8_t *base = reinterpret_cast<volatile uint8_t *>(fbAper->getVirtualAddress());
    volatile uint32_t *cmd = reinterpret_cast<volatile uint32_t *>(base + cmdOff);
    volatile uint32_t *fen = reinterpret_cast<volatile uint32_t *>(base + fenceOff);

    // Command buffer: zero it, set cmd_id (buf_size/buf_version stay 0, as upstream does), then the union.
    for (uint32_t i = 0; i < PHX_PSP_CMD_BUF_SIZE / 4; i++)
        cmd[i] = 0;
    cmd[PHX_PSP_CMD_HDR_CMD_ID_OFFSET / 4] = cmdId;
    for (uint32_t i = 0; i < nWords && i < 14; i++)
        cmd[PHX_PSP_GFX_CMD_UNION_OFFSET / 4 + i] = unionWords[i];

    uint32_t fence = ++fenceCounter;
    fen[0] = 0;

    // Ring frame at the slot the current wptr points to.
    uint32_t wptr = rreg(PHX_PSP_C2PMSG_67);
    const uint32_t ringSizeDw = PHX_PSP_RING_SIZE / 4;         // 1024
    const uint32_t frameSizeDw = PHX_PSP_GFX_FRAME_SIZE / 4;   // 16
    uint32_t slot = (wptr % ringSizeDw == 0) ? 0 : wptr / frameSizeDw;
    if (slot >= PHX_PSP_RING_SIZE / PHX_PSP_GFX_FRAME_SIZE)
        return kIOReturnInternalError;
    PhxGfxRbFrame frame;
    bzero(&frame, sizeof(frame));
    frame.cmd_buf_addr_lo = static_cast<uint32_t>(cmdMc);
    frame.cmd_buf_addr_hi = static_cast<uint32_t>(cmdMc >> 32);
    frame.fence_addr_lo = static_cast<uint32_t>(fenceMc);
    frame.fence_addr_hi = static_cast<uint32_t>(fenceMc >> 32);
    frame.fence_value = fence;
    volatile uint32_t *slotp =
        reinterpret_cast<volatile uint32_t *>(base + ringOff + static_cast<uint64_t>(slot) * PHX_PSP_GFX_FRAME_SIZE);
    const uint32_t *src = reinterpret_cast<const uint32_t *>(&frame);
    for (uint32_t i = 0; i < PHX_PSP_GFX_FRAME_SIZE / 4; i++)
        slotp[i] = src[i];

    // Drain CPU write buffers, flush the host data path, then ring the doorbell.
    __asm__ __volatile__("sfence" ::: "memory");
    hdpFlush();
    wptr = (wptr + frameSizeDw) % ringSizeDw;
    wreg(PHX_PSP_C2PMSG_67, wptr);

    // Wait for the PSP to write the fence value into VRAM (BAR0 read bypasses the CPU cache).
    uint32_t observed = 0, us = 0;
    const uint32_t budgetUs = 5000000;
    while (us < budgetUs) {
        observed = fen[0];
        if (observed == fence)
            break;
        IOSleep(1);
        us += 1000;
    }
    uint32_t status = cmd[PHX_PSP_GFX_RESP_OFFSET / 4];
    // Always succeed at the transport level so IOKit delivers the outputs; the PSP result is in out[].
    // out[1] = elapsed us (≈budget on a fence timeout), so userspace distinguishes timeout from a status code.
    out[0] = (observed == fence) ? status : 0xFFFFFFFFu;  // 0xFFFFFFFF = fence never arrived
    out[1] = us;
    out[2] = cmd[(PHX_PSP_GFX_RESP_OFFSET + 8) / 4];   // resp.fw_addr_lo / session_id
    out[3] = cmd[(PHX_PSP_GFX_RESP_OFFSET + 12) / 4];  // resp.fw_addr_hi
    return kIOReturnSuccess;
}

// Selector 103: no-payload query command (FB_FW_RESERV_ADDR/EXT only) — validates the ring without touching GPU power.
IOReturn PhxBringup::pspSubmit(uint32_t cmdId, uint64_t out[4]) {
    if (!mmio || !fbAper)
        return kIOReturnNotReady;
    if (cmdId != PHX_PSP_GFX_CMD_FB_FW_RESERV_ADDR && cmdId != PHX_PSP_GFX_CMD_FB_FW_RESERV_EXT_ADDR)
        return kIOReturnNotPermitted;
    IOLockLock(smuLock);
    IOReturn r = ringMc ? pspRunCmd(cmdId, nullptr, 0, out) : kIOReturnNotReady;
    IOLockUnlock(smuLock);
    return r;
}

// Selector 104: stage a chunk of firmware bytes into the VRAM fw_buf through BAR0 (no submit).
IOReturn PhxBringup::fwStage(uint32_t dstOffset, const void *bytes, uint32_t len) {
    if (!fbAper || !fwBufSize)
        return kIOReturnNotReady;
    if ((dstOffset & 3) || static_cast<uint64_t>(dstOffset) + len > fwBufSize)
        return kIOReturnBadArgument;
    IOLockLock(smuLock);
    volatile uint8_t *dst = reinterpret_cast<volatile uint8_t *>(fbAper->getVirtualAddress() + fwBufOff + dstOffset);
    const uint8_t *s = static_cast<const uint8_t *>(bytes);
    uint32_t i = 0;
    for (; i + 4 <= len; i += 4) {
        uint32_t v;
        memcpy(&v, s + i, 4);
        *reinterpret_cast<volatile uint32_t *>(dst + i) = v;
    }
    if (i < len) {
        uint32_t v = 0;
        memcpy(&v, s + i, len - i);
        *reinterpret_cast<volatile uint32_t *>(dst + i) = v;
    }
    __asm__ __volatile__("sfence" ::: "memory");
    IOLockUnlock(smuLock);
    return kIOReturnSuccess;
}

// Selector 105: submit GFX_CMD_ID_LOAD_IP_FW for the firmware already staged in fw_buf at fwBufOffset.
IOReturn PhxBringup::loadIpFw(uint32_t fwType, uint32_t fwBufOffset, uint32_t size, uint64_t out[4]) {
    if (!mmio || !fbAper)
        return kIOReturnNotReady;
    if ((fwBufOffset & 3) || size == 0 || static_cast<uint64_t>(fwBufOffset) + size > fwBufSize)
        return kIOReturnBadArgument;
    IOLockLock(smuLock);
    IOReturn r;
    if (!ringMc) {
        r = kIOReturnNotReady;
    } else {
        uint64_t mc = fwBufMc + fwBufOffset;
        uint32_t u[4] = {static_cast<uint32_t>(mc), static_cast<uint32_t>(mc >> 32), size, fwType};
        r = pspRunCmd(PHX_PSP_GFX_CMD_LOAD_IP_FW, u, 4, out);
    }
    IOLockUnlock(smuLock);
    return r;
}

// Selector 106: op 1 = SETUP_TMR (driver-managed TMR, Phoenix psp_13_0_4 is not in psp_skip_tmr), op 2 = AUTOLOAD_RLC.
IOReturn PhxBringup::pspCtl(uint32_t op, uint32_t arg, uint64_t out[4]) {
    if (!mmio || !fbAper)
        return kIOReturnNotReady;
    IOLockLock(smuLock);
    IOReturn r;
    if (!ringMc) {
        r = kIOReturnNotReady;
    } else if (op == 1) {
        uint32_t size = arg ? arg : 0x400000u;
        if (size > PHX_VRAM_TMR_CAP)
            size = PHX_VRAM_TMR_CAP;
        tmrSize = size;
        // psp_gfx_cmd_setup_tmr (Linux psp_prep_tmr_cmd_buf): buf_phy_addr = TMR MC address, buf_size,
        // bitfield(virt_phy_addr=1 => 0x2), system_phy_addr = the REAL system-physical address of the TMR
        // (amdgpu_gmc_vram_pa = mc - vram_start + vram_base_offset = fbPhys + tmrOff on this UMA part).
        uint64_t tmrPa = fbPhys + tmrOff;
        uint32_t u[6] = {static_cast<uint32_t>(tmrMc), static_cast<uint32_t>(tmrMc >> 32), size, 0x2u,
                         static_cast<uint32_t>(tmrPa), static_cast<uint32_t>(tmrPa >> 32)};
        r = pspRunCmd(PHX_PSP_GFX_CMD_SETUP_TMR, u, 6, out);
        if (r == kIOReturnSuccess)
            tmrSetUp = true;
    } else if (op == 2) {
        r = pspRunCmd(PHX_PSP_GFX_CMD_AUTOLOAD_RLC, nullptr, 0, out);
    } else {
        r = kIOReturnBadArgument;
    }
    IOLockUnlock(smuLock);
    return r;
}

// Selector 107: submit an arbitrary GPCOM command with six caller-supplied union dwords. For bring-up
// experiments (SETUP_TMR / LOAD_TOC parameter sweeps) without rebuilding the kext.
IOReturn PhxBringup::pspRaw(uint32_t cmdId, const uint32_t words[6], uint64_t out[4]) {
    if (!mmio || !fbAper)
        return kIOReturnNotReady;
    IOLockLock(smuLock);
    IOReturn r = ringMc ? pspRunCmd(cmdId, words, 6, out) : kIOReturnNotReady;
    IOLockUnlock(smuLock);
    return r;
}

// Polls the SMU response register for up to 2 s (Linux: usec_timeout * 20); 0 means no answer.
uint32_t PhxBringup::smuPoll() const {
    for (uint32_t i = 0; i < 200000; i++) {
        uint32_t r = rreg(PHX_SMU_RESP_REG);
        if (r)
            return r;
        IODelay(10);
    }
    return 0;
}

// One SMU 13.0.4 mailbox transaction, the sequence of Linux smu_msg_v1_send_msg().
IOReturn PhxBringup::smuMessage(uint32_t msg, uint32_t arg, uint32_t *resp, uint32_t *argAfter) {
    if (!mmio || !smuLock)
        return kIOReturnNotReady;
    IOLockLock(smuLock);
    // The first message of the boot skips the pre-poll (Linux SMU_FW_INIT): nothing may have been sent yet.
    if (smuUsed && smuPoll() == 0) {
        IOLockUnlock(smuLock);
        return kIOReturnBusy;
    }
    smuUsed = true;
    wreg(PHX_SMU_RESP_REG, 0);
    wreg(PHX_SMU_ARG_REG, arg);
    wreg(PHX_SMU_MSG_REG, msg);
    const unsigned f = fltBegin(msg, 3);
    uint32_t r = smuPoll();
    fltEnd(f);
    *resp = r;
    *argAfter = rreg(PHX_SMU_ARG_REG);
    IOLockUnlock(smuLock);
    fltEvent(kFltEvSmu, msg, arg, r);
    return r ? kIOReturnSuccess : kIOReturnTimeout;
}

// ---- power management (SMU 13.0.4) ----------------------------------------------------------------------------
// The sequence of Linux smu_v13_0_4_ppt.c / smu_v13_0.c: the driver table's MC address goes to the SMU once
// (SetDriverDramAddrHigh/Low), then TransferTableSmu2Dram(table id) has the PMFW write a table there. The table page is
// VRAM (the UMA carve-out); the CPU reads it through BAR0, like the PSP fence.

bool PhxBringup::pmSend(uint32_t msg, uint32_t arg) {
    uint32_t resp = 0, after = 0;
    if (smuMessage(msg, arg, &resp, &after) == kIOReturnSuccess && resp == PHX_PPSMC_Result_OK)
        return true;
    gPm.errors++;
    if (gPm.errors <= 8)
        IOLog("PhxBringup: pm: SMU msg 0x%x arg %u -> resp 0x%x\n", msg, arg, resp);
    return false;
}

IOReturn PhxBringup::pmTransfer(uint32_t tableId, void *out, uint32_t len) {
    if (!pmSend(PHX_PPSMC_TransferTableSmu2Dram, tableId))
        return kIOReturnError;
    volatile const uint32_t *src =
        reinterpret_cast<volatile const uint32_t *>(fbAper->getVirtualAddress() + PHX_VRAM_SMU_TABLE_OFF);
    uint32_t *dst = static_cast<uint32_t *>(out);
    for (uint32_t i = 0; i < len / 4; i++)
        dst[i] = src[i];
    return kIOReturnSuccess;
}

bool PhxBringup::pmSetup() {
    // SMU 13.0.4 only: Phoenix 0x15bf / 0x15c8 and this 780M (0x1900). Raphael (0x164e) speaks SMU 13.0.5.
    if (pciDeviceId != 0x15bf && pciDeviceId != 0x15c8 && pciDeviceId != 0x1900) {
        gPm.state = -1;
        pmDead = true;
        return false;
    }
    if (!mmio || !fbAper || !fbMcBase || PHX_VRAM_SMU_TABLE_OFF + 4096 > fbAperLen) {
        gPm.state = -2;
        pmDead = true;
        return false;
    }
    uint32_t ifv = 0, after = 0;
    if (smuMessage(PHX_PPSMC_GetDriverIfVersion, 0, &ifv, &after) != kIOReturnSuccess || ifv != PHX_PPSMC_Result_OK ||
        after != PHX_SMU13_0_4_DRIVER_IF_VERSION) {
        IOLog("PhxBringup: pm: DriverIf resp 0x%x version %u, want %u: off\n", ifv, after,
              PHX_SMU13_0_4_DRIVER_IF_VERSION);
        gPm.state = -1;
        pmDead = true;
        return false;
    }
    volatile uint32_t *page =
        reinterpret_cast<volatile uint32_t *>(fbAper->getVirtualAddress() + PHX_VRAM_SMU_TABLE_OFF);
    uint32_t nonzero = 0;
    for (uint32_t i = 0; i < 1024; i++)
        nonzero |= page[i];
    gPm.vramWasZero = nonzero == 0;
    for (uint32_t i = 0; i < 1024; i++)
        page[i] = 0;
    __asm__ __volatile__("sfence" ::: "memory");
    (void)page[0];
    hdpFlush();
    const uint64_t mc = fbMcBase + PHX_VRAM_SMU_TABLE_OFF;
    if (!pmSend(PHX_PPSMC_SetDriverDramAddrHigh, static_cast<uint32_t>(mc >> 32)) ||
        !pmSend(PHX_PPSMC_SetDriverDramAddrLow, static_cast<uint32_t>(mc))) {
        gPm.state = -3;
        if (++pmResets >= 5)
            pmDead = true;
        return false;
    }
    // the GFX range the PMFW allows (Linux smu_v13_0_4_set_fine_grain_gfx_freq_parameters)
    uint32_t dpm[PHX_SMU_DPMCLOCKS_SIZE / 4];
    if (pmTransfer(PHX_SMU_TABLE_DPMCLOCKS, dpm, sizeof(dpm)) == kIOReturnSuccess) {
        uint32_t lo = dpm[PHX_SMU_DPMCLOCKS_MINGFX_OFF / 4], hi = dpm[PHX_SMU_DPMCLOCKS_MINGFX_OFF / 4 + 1];
        if (lo >= 100 && hi <= 4000 && lo < hi) {
            gPm.dpmMin = static_cast<int>(lo);
            gPm.dpmMax = static_cast<int>(hi);
        }
    }
    IOLog("PhxBringup: pm: driver table at MC 0x%llx (page was %s), GFX DPM %d..%d MHz\n",
          (unsigned long long)mc, gPm.vramWasZero ? "clear" : "dirty", gPm.dpmMin, gPm.dpmMax);
    pmReady = true;
    pmFails = 0;
    gPm.state = 1;
    return true;
}

// HardMin <= SoftMax at every step: raising, the ceiling goes first; lowering, the floor.
bool PhxBringup::pmSetRange(int lo, int hi) {
    bool ok;
    if (lo > gPm.softMax && gPm.softMax)
        ok = pmSend(PHX_PPSMC_SetSoftMaxGfxClk, hi) && pmSend(PHX_PPSMC_SetHardMinGfxClk, lo);
    else
        ok = pmSend(PHX_PPSMC_SetHardMinGfxClk, lo) && pmSend(PHX_PPSMC_SetSoftMaxGfxClk, hi);
    if (ok) {
        gPm.hardMin = lo;
        gPm.softMax = hi;
    }
    return ok;
}

void PhxBringup::pmPolicy(const phx_smu13_0_4_metrics &m) {
    const int mode = gPmMode;
    // clocks only once the GFX block is powered and driven, and only inside the PMFW's own range
    if (!gpuReady() || !gPm.dpmMax)
        return;
    if (mode != 1 && mode != 2) {
        if (pmModeApplied && pmSetRange(gPm.dpmMin, gPm.dpmMax))
            pmModeApplied = 0;
        pmCap = 0;
        return;
    }
    const phxpm::Range r = phxpm::clampRange(0, gPmGfxMax, gPm.dpmMin, gPm.dpmMax);
    const int lo = r.lo, hi = r.hi;
    if (mode == 1) {
        // as Linux AUTO: set the range, re-assert it every ~10 s in case a GFX power-up reset it
        const uint32_t every = static_cast<uint32_t>(10000 / (gPmMs > 50 ? gPmMs : 50));
        if (pmModeApplied != 1 || gPm.hardMin != lo || gPm.softMax != hi || (every && pmTicks % every == 0))
            if (pmSetRange(lo, hi))
                pmModeApplied = 1;
        pmCap = 0;
        return;
    }
    // mode 2: an ondemand governor on the SoftMax (phx_smu_pm.h)
    const int want = phxpm::governorStep(pmCap, m.GfxActivity / 100, r, gPmUp, gPmTarget, gPmStepDown);
    if (pmModeApplied != 2 || gPm.hardMin != lo) {
        if (pmSetRange(lo, want)) {
            pmModeApplied = 2;
            pmCap = want;
        }
    } else if (want != gPm.softMax) {
        if (pmSend(PHX_PPSMC_SetSoftMaxGfxClk, static_cast<uint32_t>(want))) {   // floor unchanged: one message
            gPm.softMax = want;
            pmCap = want;
        }
    }
}

// ---- GFXOFF ----------------------------------------------------------------------------------------------------
// Linux amdgpu_gfx_off_ctrl: a request count; the first request sends DisallowGfxOff (the PMFW answers once GFX is up),
// the last release lets AllowGfxOff go out after a delay (gfx_off_delay_work, 100 ms) so a burst of accesses does not
// toggle the power island each time.
void PhxBringup::gfxAwake() const {
    if (!gfxLock)
        return;
    IOLockLock(gfxLock);
    gfxRef++;
    if (gfxOffAllowed) {
        uint32_t resp = 0, after = 0;
        const_cast<PhxBringup *>(this)->smuMessage(PHX_PPSMC_DisallowGfxOff, 0, &resp, &after);
        if (resp != PHX_PPSMC_Result_OK)
            gPm.errors++;
        gfxOffAllowed = false;
        gPm.gfxWakes++;
        gPm.gfxoffState = 2;
        // the PMFW powers GFX up before it answers; GRBM_STATUS reads 0 while it is still down
        for (int i = 0; i < 5000 && rreg(0x2004) == 0; i++)
            IODelay(10);
    }
    IOLockUnlock(gfxLock);
}

void PhxBringup::gfxRelease() const {
    if (!gfxLock)
        return;
    IOLockLock(gfxLock);
    if (gfxRef > 0)
        gfxRef--;
    gfxLastUse = mach_absolute_time();
    IOLockUnlock(gfxLock);
}

// From the PM tick: turn RLC power gating on/off as debug.phx_pm_gfxoff asks, and re-allow GFXOFF once no GC access
// has happened for debug.phx_pm_gfxoff_delay_ms.
void PhxBringup::gfxoffPolicy() {
    if (!gfxLock || !mmio)
        return;
    const bool want = gPmGfxoff == 1 && gpuReady() && pmReady;
    if (want && !gfxPgOn) {
        // gfx_v11_cntl_pg(adev, true): GFX is up here (GFXOFF has not been allowed yet)
        rlcSafeMode(true);
        uint32_t pg = rreg(kRegRlcPgCntl);
        pg = (pg | kRlcPgGfxPowerGating) & ~kRlcPgSmuHandshakeDisable;
        wreg(kRegRlcPgCntl, pg);
        wreg(kRegRlcPgDelay3, kRlcPgDelay3Gc1101);
        rlcSafeMode(false);
        gfxPgOn = true;
        IOLog("PhxBringup: gfxoff: RLC power gating on (RLC_PG_CNTL 0x%x)\n", pg);
    } else if (!want && gfxPgOn) {
        // gfx_v11_0_set_powergating_state(UNGATE): DisallowGfxOff first, then RLC power gating off
        IOLockLock(gfxLock);
        if (gfxOffAllowed) {
            uint32_t resp = 0, after = 0;
            smuMessage(PHX_PPSMC_DisallowGfxOff, 0, &resp, &after);
            gfxOffAllowed = false;
            gPm.gfxWakes++;
        }
        IOLockUnlock(gfxLock);
        rlcSafeMode(true);
        wreg(kRegRlcPgCntl, rreg(kRegRlcPgCntl) & ~kRlcPgGfxPowerGating);
        rlcSafeMode(false);
        gfxPgOn = false;
        gPm.gfxoffState = 0;
        IOLog("PhxBringup: gfxoff: off\n");
        return;
    }
    if (!gfxPgOn)
        return;
    IOLockLock(gfxLock);
    if (!gfxOffAllowed && gfxRef == 0) {
        uint64_t delay, now = mach_absolute_time();
        nanoseconds_to_absolutetime(static_cast<uint64_t>(gPmGfxoffDelayMs > 0 ? gPmGfxoffDelayMs : 0) * 1000000ull, &delay);
        if (now - gfxLastUse >= delay) {
            uint32_t resp = 0, after = 0;
            if (smuMessage(PHX_PPSMC_AllowGfxOff, 0, &resp, &after) == kIOReturnSuccess && resp == PHX_PPSMC_Result_OK) {
                gfxOffAllowed = true;
                gPm.gfxAllows++;
                gPm.gfxoffState = 1;
            } else {
                gPm.errors++;
            }
        }
    }
    IOLockUnlock(gfxLock);
}

void PhxBringup::pmStep() {
    if (pmResync) {
        pmResync = false;
        pmReady = false;
        pmModeApplied = 0;
        pmCap = 0;
        gPm.hardMin = gPm.softMax = 0;
    }
    if (pmDead || (!pmReady && !pmSetup()))
        return;
    phx_smu13_0_4_metrics m;
    if (pmTransfer(PHX_SMU_TABLE_SMU_METRICS, &m, sizeof(m)) != kIOReturnSuccess) {
        // a busy PMFW answers 0xFC now and then; ten misses in a row: send the table address again, five such
        // resets: give up rather than keep the mailbox busy
        if (++pmFails >= 10) {
            pmReady = false;
            if (++pmResets >= 5) {
                IOLog("PhxBringup: pm: metrics table keeps failing, telemetry off\n");
                gPm.state = -4;
                pmDead = true;
            }
        }
        return;
    }
    pmFails = 0;
    pmTicks++;
    gPm.updates++;
    gPm.gfxclk = m.GfxclkFrequency;
    gPm.gfxclkAvg = m.AverageGfxclkFrequency;
    gPm.busy = m.GfxActivity / 100;
    gPm.busyAvg = m.AverageGfxActivity / 100;
    gPm.fclkAvg = m.AverageFclkFrequency;
    gPm.socclk = m.SocclkFrequency;
    gPm.memclk = m.MemclkFrequency;
    gPm.socketMw = m.CurrentSocketPower;
    gPm.socketMwAvg = m.AverageSocketPower;
    gPm.coreMwAvg = m.AverageCorePower;
    gPm.apuMw = static_cast<int>(m.ApuPower);
    gPm.vddMw = m.Power[0];
    gPm.socMw = m.Power[1];
    gPm.gfxTemp = m.GfxTemperature;
    gPm.socTemp = m.SocTemperature;
    gPm.throttler = m.ThrottlerStatus;
    uint32_t c0 = 0;
    for (uint16_t r : m.AverageCoreC0Residency)
        c0 += r;
    gPm.c0 = static_cast<int>(c0 / 8);
    pmPolicy(m);
    // After a wake the GC is in its power-on state until the bring-up adopts the queues again (suspended): no RLC
    // safe mode, power gating or clock gating writes before that. cgPolicy re-applies clock gating afterwards, since
    // its override register reads the reset value then. While going to sleep, GFXOFF stays disallowed (setPowerState).
    if (suspended || isSleeping)
        return;
    gfxoffPolicy();
    cgPolicy();
}

// RLC_CGTT_MGCG_OVERRIDE, RLC_CGCG_CGLS_CTRL, RLC_CGCG_CGLS_CTRL_3D, CP_RB_WPTR_POLL_CNTL, CP_INT_CNTL_RING0,
// SDMA0_RLC_CGCG_CTRL (dwords, GC 11.0.1 / SDMA 6.0.1)
static constexpr uint32_t kCgRegs[6] = {0xEC48, 0xEC49, 0xECC5, 0x21C2, 0x306A, 0x12BC};
static constexpr uint32_t kCgMgcgOverrideOn = 0x000600c1;   // what Linux leaves: MGCG/CGCG/CGLS overrides clear
static constexpr uint32_t kCgCgcgCglsCtrlOn = 0x0000363f;   // CGCG_EN | CGLS_EN, Linux's idle threshold and CGLS rep

// From the PM tick: GFX clock gating on/off as debug.phx_pm_cg asks.
void PhxBringup::cgPolicy() {
    if (!mmio || !gpuReady())
        return;
    const bool want = gPmCg == 1;
    if (want && cgOn && (++cgChecks & 15))
        return;                                   // on: look at the override register every 16th tick
    GfxGuard awake(this);
    if (want) {
        if (cgOn && rreg(kCgRegs[0]) == kCgMgcgOverrideOn)
            return;
        if (!cgSaved) {
            for (int i = 0; i < 6; i++)
                cgOld[i] = rreg(kCgRegs[i]);
            cgSaved = true;
        }
        rlcSafeMode(true);
        wreg(kCgRegs[0], kCgMgcgOverrideOn);
        wreg(kCgRegs[1], kCgCgcgCglsCtrlOn);
        wreg(kCgRegs[2], kCgCgcgCglsCtrlOn);
        wreg(kCgRegs[3], 0x00900100);             // CP_RB_WPTR_POLL_CNTL: poll frequency 0x100, idle poll count 0x90
        wreg(kCgRegs[4], rreg(kCgRegs[4]) | 0x003c0000);   // CNTX_BUSY/EMPTY, CMP_BUSY, GFX_IDLE interrupt enables
        wreg(kCgRegs[5], rreg(kCgRegs[5]) | 0x2);           // SDMA0 CGCG enable
        rlcSafeMode(false);
        cgOn = true;
        gPm.cgState = 1;
        gPm.cgApplies++;
        IOLog("PhxBringup: clock gating on (MGCG override 0x%x -> 0x%x)\n", cgOld[0], rreg(kCgRegs[0]));
    } else if (cgOn) {
        rlcSafeMode(true);
        for (int i = 0; i < 6; i++)
            wreg(kCgRegs[i], cgOld[i]);
        rlcSafeMode(false);
        cgOn = false;
        gPm.cgState = 0;
        IOLog("PhxBringup: clock gating off\n");
    }
}

void PhxBringup::pmTick(thread_call_param_t self, thread_call_param_t) {
    PhxBringup *me = static_cast<PhxBringup *>(self);
    int ms = gPmMs;
    if (ms > 0 && !me->isSleeping)
        me->pmStep();
    if (me->pmStop || me->pmDead)
        return;
    if (ms <= 0)
        ms = 1000;          // off: look again in a second
    else if (ms < 50)
        ms = 50;
    uint64_t d;
    clock_interval_to_deadline(static_cast<uint32_t>(ms), kMillisecondScale, &d);
    thread_call_enter_delayed(me->pmCall, d);
}

bool PhxBringup::claimSession() { return OSCompareAndSwap(0, 1, &sessionOpen); }

void PhxBringup::releaseSession() { OSCompareAndSwap(1, 0, &sessionOpen); }

IOReturn PhxBringup::readRegs(uint32_t first, uint32_t count, uint32_t *out) {
    if (!mmio)
        return kIOReturnNotReady;
    uint64_t len = mmio->getLength();
    if ((static_cast<uint64_t>(first) + count) * 4 > len)
        return kIOReturnBadArgument;
    // a read inside GC while GFX is powered down returns nothing useful: wake it for the read
    const bool gc = first < kGcRegEnd && first + count > kGcRegFirst;
    if (gc)
        gfxAwake();
    volatile uint32_t *r = reinterpret_cast<volatile uint32_t *>(mmio->getVirtualAddress());
    for (uint32_t i = 0; i < count; i++)
        out[i] = r[first + i];
    if (gc)
        gfxRelease();
    return kIOReturnSuccess;
}

IOReturn PhxBringup::newUserClient(task_t owningTask, void *securityID, UInt32 type, IOUserClient **handler) {
    // the sysctls go up with the first client, from user space, rather than in start(): the bootloader injects this
    // kext into the boot collection, and it starts long before the rest of BSD
    if (!gSysctlUp && OSCompareAndSwap(0, 1, &gSysctlUp)) {
        sysctl_register_oid(&sysctl__debug_phxbos_flush);
        sysctl_register_oid(&sysctl__debug_phxbos_flush_bytes);
        sysctl_register_oid(&sysctl__debug_phx_hang_ms);
        sysctl_register_oid(&sysctl__debug_phx_hang_kills);
        for (struct sysctl_oid *o : kPmOids)
            sysctl_register_oid(o);
        for (struct sysctl_oid *o : kMemOids)
            sysctl_register_oid(o);
    }
    if (type != PHXN_UC_TYPE)
        return kIOReturnBadArgument;
    IOAccelPhxNativeClient *client = OSTypeAlloc(IOAccelPhxNativeClient);
    if (!client)
        return kIOReturnNoMemory;
    if (!client->initWithTask(owningTask, securityID, type) || !client->attach(this)) {
        client->release();
        return kIOReturnNoMemory;
    }
    if (!client->start(this)) {
        client->detach(this);
        client->release();
        return kIOReturnExclusiveAccess;
    }
    *handler = client;
    return kIOReturnSuccess;
}

// ---- user client ----------------------------------------------------------------------------------------

bool IOAccelPhxNativeClient::initWithTask(task_t owningTask, void *securityID, UInt32 type) {
    if (!IOUserClient::initWithTask(owningTask, securityID, type))
        return false;
    privileged = clientHasPrivilege(owningTask, kIOClientPrivilegeAdministrator) == kIOReturnSuccess;
    task = owningTask;
    pid = proc_selfpid();
    proc_selfname(pname, sizeof(pname));
    lock = IOLockAlloc();
    bos = static_cast<Bo *>(IOMallocZero(sizeof(Bo) * PHXN_MAX_BOS));
    maps = static_cast<Map *>(IOMallocZero(sizeof(Map) * kMaxMaps));
    zombies = static_cast<Zombie *>(IOMallocZero(sizeof(Zombie) * kMaxZombies));
    return lock && bos && maps && zombies;
}

bool IOAccelPhxNativeClient::start(IOService *provider) {
    owner = OSDynamicCast(PhxBringup, provider);
    if (!owner)
        return false;
    // E9: several processes at once, each in its own GPUVM context (vmidAlloc); the first one still marks the session
    if (owner->claimSession())
        sessionClaimed = true;
    if (!IOUserClient::start(provider))
        return false;
    phxClientRegister(this, true);
    return true;
}

// Only after a successful vmidFree. Otherwise ownership belongs to the provider's
// quarantine record; this client must neither release nor dereference those arrays.
// The open-client gauge of dead mappings: a closed client's are cleared with its context (freeAll) or held with it
// (quarantine, counted there).
void IOAccelPhxNativeClient::dropDeadCount() {
    for (; nDead; nDead--)
        OSDecrementAtomic(&gMemDeadMaps);
}

void IOAccelPhxNativeClient::freeAll() {
    if (quarantined) {
        dropDeadCount();
        return;
    }
    if (bos)
        for (uint32_t h = 1; h < PHXN_MAX_BOS; h++)
            if (bos[h].md)
                boRelease(bos[h], h);
    reapZombies(true);
    // vmidFree drained and cleared the whole context: no mapping, dead or live, is left in a page table
    if (maps)
        for (int i = 0; i < kMaxMaps; i++)
            maps[i] = Map{};
    dropDeadCount();
}

void IOAccelPhxNativeClient::closeVm() {
    if (vmid && owner) {
        quarantined = !owner->vmidFree(vmid, lastSeq);
        if (quarantined) {
            if (!owner->holdVmMemory(vmid, lastSeq, pid, bos, zombies, nZombies)) {
                // Unsupported teardown/invariant failure: retain descriptors forever,
                // as before, rather than releasing memory without a valid reservation.
                owner->failDma(vmid, "could not preserve quarantine ownership");
                OSIncrementAtomic(&gMemQuarantined);
                OSIncrementAtomic(&gMemQuarantineTotal);
            }
            IOLog("PhxBringup: retaining GPU memory for closed pid %d (%s), ctx %u\n", pid, pname, vmid);
        }
        vmid = 0;   // closed clients cannot use the provider's retained context again
    }
}

IOReturn IOAccelPhxNativeClient::clientClose() {
    phxClientRegister(this, false);
    if (lock)
        IOLockLock(lock);
    closing = true;   // serialize teardown against submissions and BO/VA changes
    closeVm();
    freeAll();
    if (lock)
        IOLockUnlock(lock);
    if (sessionClaimed && owner) {
        owner->releaseSession();
        sessionClaimed = false;
    }
    terminate();
    return kIOReturnSuccess;
}

void IOAccelPhxNativeClient::free() {
    phxClientRegister(this, false);
    closing = true;
    closeVm();
    freeAll();
    if (sessionClaimed && owner)
        owner->releaseSession();
    if (bos)
        IOFree(bos, sizeof(Bo) * PHXN_MAX_BOS);
    bos = nullptr;
    if (maps)
        IOFree(maps, sizeof(Map) * kMaxMaps);
    maps = nullptr;
    if (zombies)
        IOFree(zombies, sizeof(Zombie) * kMaxZombies);
    zombies = nullptr;
    if (lock)
        IOLockFree(lock);
    IOUserClient::free();
}

IOAccelPhxNativeClient::Bo *IOAccelPhxNativeClient::findBo(uint32_t h) {
    if (!bos || h == 0 || h >= PHXN_MAX_BOS || !bos[h].md)
        return nullptr;
    return &bos[h];
}

IOReturn IOAccelPhxNativeClient::clientMemoryForType(UInt32 type, IOOptionBits *options, IOMemoryDescriptor **memory) {
    IOLockLock(lock);
    if (closing) {
        IOLockUnlock(lock);
        return kIOReturnNotReady;
    }
    Bo *b = findBo(type);
    if (!b) {
        IOLockUnlock(lock);
        return kIOReturnNotFound;
    }
    b->md->retain();
    b->exported = true;   // user space may write it from now on: never a late-write trap candidate
    *memory = b->md;
    *options = 0;
    IOLockUnlock(lock);
    return kIOReturnSuccess;
}

// Exact shape check, as in the contract: scalar counts and struct sizes must match.
static bool shape(const IOExternalMethodArguments *a, uint32_t sin, uint32_t sout, uint32_t stin, uint32_t stout) {
    return a->scalarInputCount == sin && a->scalarOutputCount == sout && a->structureInputSize == stin &&
           a->structureOutputSize == stout && !a->structureInputDescriptor && !a->structureOutputDescriptor;
}

IOReturn IOAccelPhxNativeClient::externalMethod(uint32_t selector, IOExternalMethodArguments *a,
                                                IOExternalMethodDispatch *, OSObject *, void *) {
    if (selector == PHXN_SEL_WAITSEQ)
        return doWaitSeq(a);
    if (selector == PHXN_SEL_TOPOLOGY)
        return doTopology(a);
    if (selector == PHXN_SEL_SURF_GPU_MARK)   // no client state: a ready mark must not wait behind a submission
        return doSurfGpuMark(a);

    IOLockLock(lock);
    IOReturn r;
    if (closing || (selector != PHXN_SEL_HELLO && !hello)) {
        r = kIOReturnNotReady;
    } else {
        switch (selector) {
        case PHXN_SEL_HELLO:     r = doHello(a); break;
        case PHXN_SEL_QUERYINFO: r = doQueryInfo(a); break;
        case PHXN_SEL_READREGS:  r = doReadRegs(a); break;
        case PHXN_SEL_BOCREATE:  r = doBoCreate(a); break;
        case PHXN_SEL_BOFREE:    r = doBoFree(a); break;
        case PHXN_SEL_BOIMPORTHOST: r = doBoImportHost(a); break;
        case PHXN_SEL_GEMVA:     r = doGemVa(a); break;
        case PHXN_SEL_CTX:       r = doCtx(a); break;
        case PHXN_SEL_SUBMIT:    r = doSubmit(a); break;
        case PHXN_SEL_DBG_SMU:   r = doDbgSmu(a); break;
        case PHXN_SEL_DBG_PSP_RING: r = doDbgPspRing(a); break;
        case PHXN_SEL_DBG_VRAM_READ: r = doDbgVramRead(a); break;
        case PHXN_SEL_DBG_PSP_SUBMIT: r = doDbgPspSubmit(a); break;
        case PHXN_SEL_DBG_FW_STAGE: r = doDbgFwStage(a); break;
        case PHXN_SEL_DBG_PSP_LOADIPFW: r = doDbgLoadIpFw(a); break;
        case PHXN_SEL_DBG_PSP_CTL: r = doDbgPspCtl(a); break;
        case PHXN_SEL_DBG_PSP_RAW: r = doDbgPspRaw(a); break;
        case PHXN_SEL_DBG_WRITE_REG: r = doDbgWriteReg(a); break;
        case PHXN_SEL_DBG_VRAM_WRITE: r = doDbgVramWrite(a); break;
        case PHXN_SEL_DBG_DOORBELL: r = doDbgDoorbell(a); break;
        case PHXN_SEL_DBG_SYSMEM: r = doDbgSysMem(a); break;
        case PHXN_SEL_DBG_ADOPTQ: r = doDbgAdoptQueue(a); break;
        case PHXN_SEL_DBG_CLAIM: r = doDbgClaim(a); break;
        default:                 r = kIOReturnBadArgument; break;
        }
    }
    IOLockUnlock(lock);
    return r;
}

IOReturn IOAccelPhxNativeClient::doHello(IOExternalMethodArguments *a) {
    if (!shape(a, 2, 4, 0, 0))
        return kIOReturnBadArgument;
    if (a->scalarInput[1] != 0 && a->scalarInput[1] != PHXN_HELLO_F_MINOR)
        return kIOReturnBadArgument;
    if (a->scalarInput[0] != PHXN_ABI_VERSION)
        return kIOReturnUnsupported;
    hello = true;
    a->scalarOutput[0] = PHXN_ABI_VERSION | (a->scalarInput[1] ? static_cast<uint64_t>(PHXN_ABI_MINOR) << 16 : 0);
    a->scalarOutput[1] = PHX_KEXT_BUILD;
    a->scalarOutput[2] = PHXN_MAX_IBS;
    a->scalarOutput[3] = PHXN_VMID;
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doQueryInfo(IOExternalMethodArguments *a) {
    if (!shape(a, 0, 0, 0, sizeof(phxn_info)))
        return kIOReturnBadArgument;
    phxn_info inf;
    bzero(&inf, sizeof(inf));
    inf.abi_version = PHXN_ABI_VERSION;
    inf.kext_build = PHX_KEXT_BUILD;
    inf.reserved[2] = PHXN_ABI_MINOR;
    inf.flags = PHXN_INFO_S1B_POSITIVE | PHXN_INFO_NATIVE_BOOT;
    inf.vmid = PHXN_VMID;
    inf.gb_addr_config = kGbAddrConfig;
    inf.gc_version = kGcVersion;
    inf.ring_size_dw = 4096;
    inf.max_ibs = PHXN_MAX_IBS;
    inf.vram_vis_total = kVisTotal;
    inf.vram_vis_free = kVisTotal - visUsed;
    inf.vram_hi_total = kHiTotal;
    inf.vram_hi_free = kHiTotal - hiUsed;
    inf.gtt_cap = kGttCap;
    inf.gtt_used = gttUsed;
    inf.gtt_max_bo = kGttMaxBo;
    inf.seq_emitted = emitted;
    inf.seq_retired = owner->gpuReady() ? owner->gpuRetired() : emitted;
    inf.va_low_first = 0x10000;
    inf.va_low_last = 0x7FFFFFFFFFFFull;
    inf.va_high_first = 0xFFFF800000000000ull;
    inf.va_high_last = 0xFFFFFFFFFFFFFFFFull;
    inf.max_bos = PHXN_MAX_BOS;
    inf.fence_slots = PHXN_FENCE_SLOTS;
    bcopy(&inf, a->structureOutput, sizeof(inf));
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doTopology(IOExternalMethodArguments *a) {
    if (!shape(a, 0, 0, 0, sizeof(phx_topology)))
        return kIOReturnBadArgument;
    const phx_topology *p = owner->capturedTopology();
    if (!p)
        return kIOReturnUnsupported;
    bcopy(p, a->structureOutput, sizeof(*p));
    return kIOReturnSuccess;
}

static constexpr uint64_t kGoldenTscUpper = 0x16a2d;
IOReturn IOAccelPhxNativeClient::doReadRegs(IOExternalMethodArguments *a) {
    if (a->scalarInputCount != 3 || a->scalarOutputCount != 0 || a->structureInputSize != 0)
        return kIOReturnBadArgument;
    uint64_t count = a->scalarInput[1];
    if (count < 1 || count > 16 || a->scalarInput[2] != 0xFFFFFFFFull || a->structureOutputSize != count * 4 ||
        a->scalarInput[0] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    // SMUIO's GOLDEN_TSC (upper 0x16a2d, lower 0x16a2e on Phoenix, SMUIO 13.0.7 base 0x16a00) is the 100 MHz counter the
    // CP stamps command buffers with: every client may read it (Mesa's AMDGPU_INFO_TIMESTAMP, which calibrates GPU
    // times against the host's; without it Metal's GPUStartTime/GPUEndTime were 0 in every app).
    const uint64_t first = a->scalarInput[0];
    const bool tsc = first >= kGoldenTscUpper && first + count <= kGoldenTscUpper + 2;
    if (!privileged && !tsc)
        return kIOReturnNotPrivileged;
    return owner->readRegs(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(count),
                           static_cast<uint32_t *>(a->structureOutput));
}

IOReturn IOAccelPhxNativeClient::doBoCreate(IOExternalMethodArguments *a) {
    if (!owner->dmaSafe())
        return kIOReturnNotReady;
    if (!shape(a, 0, 4, sizeof(phxn_gem_create_in), 0))
        return kIOReturnBadArgument;
    const phxn_gem_create_in *in = static_cast<const phxn_gem_create_in *>(a->structureInput);
    uint64_t size = in->bo_size;
    if (size == 0)
        return kIOReturnBadArgument;
    size = (size + 4095) & ~4095ull;
    uint64_t align = in->alignment;
    if (align && ((align & (align - 1)) || align > (2ull << 20)))
        return kIOReturnBadArgument;
    if (align < 4096)
        align = 4096;
    reapZombies(false);
    const uint64_t d = in->domains, f = in->domain_flags;
    if (d == 0 || (d & ~static_cast<uint64_t>(PHX_AMDGPU_GEM_DOMAIN_GTT | PHX_AMDGPU_GEM_DOMAIN_VRAM)))
        return kIOReturnUnsupported;
    if (f & (PHX_AMDGPU_GEM_CREATE_ENCRYPTED | PHX_AMDGPU_GEM_CREATE_CP_MQD_GFX9 | PHX_AMDGPU_GEM_CREATE_PREEMPTIBLE))
        return kIOReturnUnsupported;

    // VRAM the CPU never touches goes to the high pool first, so the CPU-visible pool stays for what needs it (RADV's
    // shader arena, upload and readback buffers): build 37 filled the visible pool first with everything. A BO that
    // also names GTT falls back to it when both VRAM pools are full.
    uint32_t domain = 0, bits = 0;
    uint64_t *pool = nullptr;
    const bool gttOk = (d & PHX_AMDGPU_GEM_DOMAIN_GTT) && size <= kGttMaxBo && gttUsed + size <= kGttCap;
    if (d & PHX_AMDGPU_GEM_DOMAIN_VRAM) {
        // Visible pool first, the high pool only once it is full (as build 37 did): build 38-42 put every
        // CPU-inaccessible BO in the high pool from the start, and the machine began to reset with no panic.
        const bool noCpu = (f & PHX_AMDGPU_GEM_CREATE_NO_CPU_ACCESS) && !(f & PHX_AMDGPU_GEM_CREATE_CPU_ACCESS_REQUIRED);
        if (visUsed + size <= kVisTotal) {
            domain = 4;
            bits = PHXN_PLACED_CPU_MAPPABLE | PHXN_PLACED_ZEROED;
            pool = &visUsed;
        } else if (noCpu && hiUsed + size <= kHiTotal) {
            domain = 4;
            bits = PHXN_PLACED_HI_POOL | PHXN_PLACED_ZEROED;
            pool = &hiUsed;
        } else if (!gttOk) {
            memRefused(noCpu ? &gMemRefHi : &gMemRefVis, noCpu ? "VRAM (both pools full)" : "CPU-visible VRAM", size);
            return kIOReturnNoMemory;
        }
    } else if (!gttOk) {
        memRefused(&gMemRefGtt, "GTT", size);
        return kIOReturnNoMemory;
    }
    if (!pool) {
        domain = 2;
        bits = PHXN_PLACED_ZEROED;
        pool = &gttUsed;
    }

    uint32_t h = 1;
    while (h < PHXN_MAX_BOS && bos[h].md)
        h++;
    if (h >= PHXN_MAX_BOS) {
        memRefused(&gMemRefHandles, "BO handle", size);
        return kIOReturnNoResources;
    }
    if (!memCharge(size))
        return kIOReturnNoMemory;

    // Page alignment only: the GPU maps BOs page by page, and the client picks the VA (GEMVA) with its own alignment.
    // Handed to IOBufferMemoryDescriptor, RADV's 64 KiB..2 MiB alignment made every allocation PHYSICALLY CONTIGUOUS
    // (XNU allocates an alignment above the page size with kmem_alloc_contig): once memory was fragmented, every
    // buffer of 8 MiB or more failed after a 400 ms search, and each Metal app spent ~0.8 s at launch (2026-10-21).
    (void)align;
    IOBufferMemoryDescriptor *md = IOBufferMemoryDescriptor::inTaskWithOptions(
        kernel_task, kIODirectionInOut | kIOMemoryKernelUserShared, size, PAGE_SIZE);
    if (!md) {
        memUncharge(size);
        memRefused(&gMemRefAlloc, "kernel allocation", size);
        return kIOReturnNoMemory;
    }
    bzero(md->getBytesNoCopy(), size);
    *pool += size;
    bos[h] = Bo{md, size, domain, bits, static_cast<uint8_t *>(md->getBytesNoCopy()), false};
    a->scalarOutput[0] = h;
    a->scalarOutput[1] = size;
    a->scalarOutput[2] = domain;
    a->scalarOutput[3] = bits;
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doBoFree(IOExternalMethodArguments *a) {
    if (!shape(a, 1, 0, 0, 0))
        return kIOReturnBadArgument;
    uint32_t h = static_cast<uint32_t>(a->scalarInput[0]);
    Bo *b = findBo(h);
    if (!b)
        return kIOReturnNotFound;
    reapZombies(false);
    if (!owner->dmaSafe())
        return kIOReturnNotReady;
    // Check capacity before changing mappings, accounting or ownership. Never force-reap unfinished BOs.
    if (nZombies == kMaxZombies) {
        for (int i = 0; i < 2000 && owner->dmaSafe() && owner->gpuRetired() < lastSeq; i++)
            IOSleep(1);
        reapZombies(false);
        if (nZombies == kMaxZombies)
            return kIOReturnNoResources;
    }
    // One reading of the retired sequence decides both the mappings and the pages (B-49): a second, newer reading
    // could release pages whose dead mapping the first reading had left in place.
    const uint64_t done = owner->gpuReady() ? owner->gpuRetired() : 0;
    const bool inFlight = (lastSeq && (!owner->gpuReady() || done < lastSeq)) || (vmid && owner->gpuParked());
    if (inFlight) {
        // The GPU may still read or write it: its mappings stay (dead) until lastSeq retires, then reapZombies
        // removes them before it releases the pages. b62 removed the mappings here at once (E9's mapping-error write).
        for (int i = 0; i < kMaxMaps; i++)
            if (maps[i].used && !maps[i].dead && maps[i].handle == h) {
                if (vmid) {
                    maps[i].dead = true;
                    maps[i].deadSeq = lastSeq;
                    nDead++;
                    OSIncrementAtomic(&gMemDeadMaps);
                    OSIncrementAtomic(&gMemDeadTotal);
                } else {
                    maps[i].used = false;   // never in a page table
                }
            }
    } else {
        // Retired: every dead mapping (deadSeq <= lastSeq <= done), this BO's among them, goes first, then its own.
        if (!reapDeadMaps(done) || !boUnmapAll(h))
            return kIOReturnTimeout;
    }
    if (b->host)
        hostUsed -= b->size;
    else if (b->domain == 2)
        gttUsed -= b->size;
    else if (b->bits & PHXN_PLACED_HI_POOL)
        hiUsed -= b->size;
    else
        visUsed -= b->size;
    if (inFlight) {
        zombies[nZombies++] = Zombie{b->md, b->size, lastSeq, b->host, b->kva, b->exported, h};
        OSIncrementAtomic(&gMemDeferred);
        *b = Bo{};
        return kIOReturnSuccess;
    }
    boRelease(*b, h);
    return kIOReturnSuccess;
}

// Drops every live GPU mapping of handle h: the map slots and the page table entries (and the TLB) behind them.
// Dead mappings are left to reapDeadMaps: their handle may be an older BO's.
bool IOAccelPhxNativeClient::boUnmapAll(uint32_t h) {
    for (int i = 0; i < kMaxMaps; i++) {
        if (maps[i].used && !maps[i].dead && maps[i].handle == h) {
            if (vmid && owner->vmUnmap(vmid, maps[i].va, maps[i].size) != kIOReturnSuccess)
                return false;
            maps[i].used = false;
        }
    }
    return true;
}

// B-49: removes the page table entries of every dead mapping the GPU has retired (deadSeq <= done). False when one
// could not be removed (GPU parked for a sleep, TLB invalidation failed, or DMA no longer safe): the pages behind it
// must then stay held, and its VA range must not be reused.
bool IOAccelPhxNativeClient::reapDeadMaps(uint64_t done) {
    if (!maps || !nDead)
        return true;
    if (!owner || !owner->dmaSafe())
        return false;
    for (int i = 0; i < kMaxMaps && nDead; i++) {
        Map &m = maps[i];
        if (!m.used || !m.dead || m.deadSeq > done)
            continue;
        if (vmid && owner->vmUnmap(vmid, m.va, m.size) != kIOReturnSuccess)
            return false;
        m = Map{};
        nDead--;
        OSDecrementAtomic(&gMemDeadMaps);
    }
    return true;
}

// Bounded wait (2 s) for the GPU to retire `seq`. Only the client lock is held: completion needs none of it.
bool IOAccelPhxNativeClient::waitRetired(uint64_t seq) {
    for (int i = 0; i < 2000 && owner->dmaSafe() && owner->gpuReady() && owner->gpuRetired() < seq; i++)
        IOSleep(1);
    return owner->dmaSafe() && owner->gpuReady() && owner->gpuRetired() >= seq;
}

// `all` is reserved for freeAll after a successful context drain and invalidation. An unavailable GPU
// is not a completed fence; ordinary reaping must keep its unfinished buffers pinned.
void IOAccelPhxNativeClient::reapZombies(bool all) {
    if (!zombies || (owner && !owner->dmaSafe()))
        return;
    const uint64_t done = (owner && owner->gpuReady()) ? owner->gpuRetired() : 0;
    // B-49: a zombie's dead mappings were made at or before its seq, so with the same `done` they are gone before
    // its pages. If one could not be removed, nothing is released.
    if (!all && !reapDeadMaps(done))
        return;
    if (!nZombies)
        return;
    uint32_t keep = 0;
    for (uint32_t i = 0; i < nZombies; i++) {
        Zombie &z = zombies[i];
        if (!all && z.seq > done) {
            zombies[keep++] = z;
            continue;
        }
        if (z.host)
            z.md->complete();
        // B-54 late-write trap: a driver-only buffer is watched before its pages go back
        if (z.host || z.exported || !z.kva || !owner || !owner->lateTrapTake(z.md, z.kva, z.size, pid, z.handle))
            z.md->release();
        memUncharge(z.size);
    }
    nZombies = keep;
}

void IOAccelPhxNativeClient::boRelease(Bo &b, uint32_t handle) {
    if (b.host)
        b.md->complete();
    // B-54 late-write trap: a driver-only buffer is watched before its pages go back
    if (b.host || b.exported || !b.kva || !owner || !owner->lateTrapTake(b.md, b.kva, b.size, pid, handle))
        b.md->release();
    memUncharge(b.size);
    b = Bo{};
}

// PHXN_SEL_BOIMPORTHOST (ABI 1.9, VK_EXT_external_memory_host): a BO over the caller's own pages, wired for as long as
// it lives, GPU-mapped later through GemVa like any other. The kext reported ABI 1.12 without it, so every import
// RADV made (no-copy buffers, IOSurface textures over their surfaces' pages) failed and fell back to copies
// (2026-10-20). in: [0] host VA [1] size (both page-aligned) [2] flags 0 [3] GPU VA 0; out: [0] handle [1] size
// [2] GPU VA 0 [3] placement bits.
IOReturn IOAccelPhxNativeClient::doBoImportHost(IOExternalMethodArguments *a) {
    if (!owner->dmaSafe())
        return kIOReturnNotReady;
    if (!shape(a, 4, 4, 0, 0))
        return kIOReturnBadArgument;
    const uint64_t va = a->scalarInput[0], size = a->scalarInput[1];
    if (!va || !size || (va & 4095) || (size & 4095) || a->scalarInput[2] || a->scalarInput[3] || !task)
        return kIOReturnBadArgument;
    if (size > kHostMaxBo || hostUsed + size > kHostCap) {
        memRefused(&gMemRefHost, "host import", size);
        return kIOReturnNoMemory;
    }
    uint32_t h = 1;
    while (h < PHXN_MAX_BOS && bos[h].md)
        h++;
    if (h >= PHXN_MAX_BOS) {
        memRefused(&gMemRefHandles, "BO handle (host import)", size);
        return kIOReturnNoResources;
    }
    if (!memCharge(size))
        return kIOReturnNoMemory;
    IOMemoryDescriptor *md = IOMemoryDescriptor::withAddressRange(va, size, kIODirectionInOut, task);
    if (!md) {
        memUncharge(size);
        return kIOReturnNoMemory;
    }
    const IOReturn r = md->prepare();
    if (r != kIOReturnSuccess) {
        md->release();
        memUncharge(size);
        return r;
    }
    hostUsed += size;
    bos[h] = Bo{md, size, 2, 0, nullptr, true};
    a->scalarOutput[0] = h;
    a->scalarOutput[1] = size;
    a->scalarOutput[2] = 0;
    a->scalarOutput[3] = 0;
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doGemVa(IOExternalMethodArguments *a) {
    if (!shape(a, 0, 0, sizeof(phxn_gem_va), 0))
        return kIOReturnBadArgument;
    const phxn_gem_va *v = static_cast<const phxn_gem_va *>(a->structureInput);
    if (v->_pad || v->vm_timeline_point || v->vm_timeline_syncobj_out || v->num_syncobj_handles ||
        v->input_fence_syncobj_handles)
        return kIOReturnBadArgument;
    if (v->handle == 0 || (v->flags & PHX_AMDGPU_VM_PAGE_PRT))
        return kIOReturnUnsupported;
    if (v->operation == PHX_AMDGPU_VA_OP_CLEAR || v->operation == PHX_AMDGPU_VA_OP_REPLACE)
        return kIOReturnUnsupported;
    if (v->operation != PHX_AMDGPU_VA_OP_MAP && v->operation != PHX_AMDGPU_VA_OP_UNMAP)
        return kIOReturnBadArgument;
    Bo *b = findBo(v->handle);
    if (!b)
        return kIOReturnNotFound;
    if (!vaCanonical(v->va_address))
        return kIOReturnBadArgument;
    const uint64_t va = v->va_address & kVaMask;
    if (((v->va_address | v->offset_in_bo | v->map_size) & 4095) || v->map_size == 0)
        return kIOReturnBadArgument;
    // orch-108: overflow-checked, so a wrapped sum cannot pass for a range inside the GPU VA space or the BO
    // (va <= 2^48 - 1 after the mask, so the subtraction cannot underflow).
    if (va < 0x10000 || v->map_size > (1ull << 48) - va)
        return kIOReturnBadArgument;
    if (v->offset_in_bo > b->size || v->map_size > b->size - v->offset_in_bo)
        return kIOReturnBadArgument;

    if (v->operation == PHX_AMDGPU_VA_OP_MAP) {
        // B-49: a dead mapping over this range (or holding the last free slot) belongs to work still in flight. The
        // range is reused only after that work retires and the old entries are removed and flushed: wait for it
        // (bounded), and refuse with nothing changed if it does not retire.
        int freei = -1;
        for (int pass = 0; pass < 2; pass++) {
            const bool reaped = reapDeadMaps(owner->gpuReady() ? owner->gpuRetired() : 0);
            freei = -1;
            bool blocked = false;       // deadSeq may be 0 (dropped while parked before any submission)
            uint64_t waitFor = 0;
            for (int i = 0; i < kMaxMaps; i++) {
                if (!maps[i].used) {
                    if (freei < 0)
                        freei = i;
                    continue;
                }
                if (va < maps[i].va + maps[i].size && maps[i].va < va + v->map_size) {
                    if (!maps[i].dead)
                        return kIOReturnBadArgument;
                    blocked = true;
                    if (maps[i].deadSeq > waitFor)
                        waitFor = maps[i].deadSeq;
                }
            }
            if (!blocked && freei < 0 && nDead) {
                blocked = true;
                waitFor = lastSeq;   // every dead mapping was made at or before lastSeq
            }
            if (!blocked)
                break;
            // A dead mapping in the way that could not be removed (parked for a sleep, DMA unsafe): waiting cannot
            // help. A failed removal elsewhere does not block this range; vmMap applies its own checks.
            if (!reaped) {
                OSIncrementAtomic(&gMemMapRefused);
                return kIOReturnNotReady;
            }
            if (pass == 0)
                OSIncrementAtomic(&gMemMapWaits);
            if (pass == 1 || !waitRetired(waitFor)) {
                OSIncrementAtomic(&gMemMapRefused);
                return kIOReturnBusy;
            }
        }
        if (freei < 0) {
            memRefused(&gMemRefMaps, "GPU map slot", v->map_size);
            return kIOReturnNoMemory;
        }
        maps[freei] = Map{true, v->handle, va, v->map_size, v->offset_in_bo, v->flags};
        if (owner->gpuReady()) {
            // permission and MTYPE belong to this mapping, not to the BO (RADV also maps a writable BO's page read-only)
            const IOReturn r = ensureVmid() ? owner->vmMap(vmid, va, b->md, v->offset_in_bo, v->map_size, v->flags)
                                            : kIOReturnNoResources;
            if (r != kIOReturnSuccess) {
                maps[freei].used = false;
                return r;
            }
        }
        return kIOReturnSuccess;
    }
    for (int i = 0; i < kMaxMaps; i++) {
        if (maps[i].used && !maps[i].dead && maps[i].handle == v->handle && maps[i].va == va &&
            maps[i].size == v->map_size) {
            // B-49: in flight, the entries stay until lastSeq retires (reapDeadMaps); the BO itself stays alive (or
            // becomes a zombie of at least that seq), so they never point at released pages.
            if (vmid && ((lastSeq && (!owner->gpuReady() || owner->gpuRetired() < lastSeq)) || owner->gpuParked())) {
                maps[i].dead = true;
                maps[i].deadSeq = lastSeq;
                nDead++;
                OSIncrementAtomic(&gMemDeadMaps);
                OSIncrementAtomic(&gMemDeadTotal);
                return kIOReturnSuccess;
            }
            if (vmid) {
                const IOReturn r = owner->vmUnmap(vmid, va, v->map_size);
                if (r != kIOReturnSuccess)
                    return r;
            }
            maps[i].used = false;
            return kIOReturnSuccess;
        }
    }
    return kIOReturnBadArgument;
}

IOReturn IOAccelPhxNativeClient::doCtx(IOExternalMethodArguments *a) {
    if (!shape(a, 0, 0, sizeof(phxn_ctx), sizeof(phxn_ctx)))
        return kIOReturnBadArgument;
    phxn_ctx in, out;
    bcopy(a->structureInput, &in, sizeof(in));
    bzero(&out, sizeof(out));
    if (in.op == PHX_AMDGPU_CTX_OP_ALLOC_CTX) {
        uint32_t id = 1;
        while (id <= PHXN_MAX_CTX && ctx[id])
            id++;
        if (id > PHXN_MAX_CTX)
            return kIOReturnNoResources;
        ctx[id] = true;
        out.op = id;
    } else if (in.op == PHX_AMDGPU_CTX_OP_FREE_CTX) {
        if (in.ctx_id == 0 || in.ctx_id > PHXN_MAX_CTX || !ctx[in.ctx_id])
            return kIOReturnNotFound;
        ctx[in.ctx_id] = false;
    } else if (in.op != PHX_AMDGPU_CTX_OP_QUERY_STATE2) {
        return kIOReturnBadArgument;
    }
    bcopy(&out, a->structureOutput, sizeof(out));
    return kIOReturnSuccess;
}

bool IOAccelPhxNativeClient::ibCovered(uint64_t vaCanon, uint64_t bytes) {
    uint64_t cur = vaCanon & kVaMask;
    const uint64_t end = cur + bytes;
    while (cur < end) {
        bool ok = false;
        for (int i = 0; i < kMaxMaps; i++) {
            const Map &mp = maps[i];
            if (mp.used && !mp.dead && (mp.flags & PHX_AMDGPU_VM_PAGE_EXECUTABLE) && cur >= mp.va &&
                cur < mp.va + mp.size) {
                cur = mp.va + mp.size < end ? mp.va + mp.size : end;
                ok = true;
                break;
            }
        }
        if (!ok)
            return false;
    }
    return true;
}

IOReturn IOAccelPhxNativeClient::doSubmit(IOExternalMethodArguments *a) {
    if (!owner->dmaSafe())
        return kIOReturnNotReady;
    if (a->scalarInputCount != 0 || a->scalarOutputCount != 1 || a->structureOutputSize != 0 ||
        a->structureInputDescriptor || a->structureInputSize < 64 ||
        a->structureInputSize > 32 + 32 * PHXN_MAX_IBS)
        return kIOReturnBadArgument;
    const uint8_t *in = static_cast<const uint8_t *>(a->structureInput);
    phxn_cs_in h;
    bcopy(in, &h, sizeof(h));
    if (h.abi != PHXN_ABI_VERSION || h.num_ibs < 1 || h.num_ibs > PHXN_MAX_IBS ||
        a->structureInputSize != sizeof(h) + h.num_ibs * sizeof(phxn_cs_ib) || h.reserved != 0 ||
        (h.flags & ~PHXN_CS_HAS_FENCE))
        return kIOReturnBadArgument;
    if (h.ctx_id == 0 || h.ctx_id > PHXN_MAX_CTX || !ctx[h.ctx_id])
        return kIOReturnNotFound;

    for (uint32_t i = 0; i < h.num_ibs; i++) {
        phxn_cs_ib ib;
        bcopy(in + sizeof(h) + i * sizeof(ib), &ib, sizeof(ib));
        if (ib._pad || (ib.ip_type != PHX_AMDGPU_HW_IP_GFX && ib.ip_type != PHX_AMDGPU_HW_IP_COMPUTE) || ib.ip_instance != 0 || ib.ring != 0)
            return kIOReturnBadArgument;
        if (ib.ib_bytes == 0 || (ib.ib_bytes & 3) || ib.ib_bytes > 0xFFFFFu * 4)
            return kIOReturnBadArgument;
        if (!vaCanonical(ib.va_start) || (ib.va_start & 3))
            return kIOReturnBadArgument;
        if (ib.flags & (PHX_AMDGPU_IB_FLAG_CE | PHX_AMDGPU_IB_FLAG_RESET_GDS_MAX_WAVE_ID | PHX_AMDGPU_IB_FLAGS_SECURE))
            return kIOReturnUnsupported;
        // EMIT_MEM_SYNC (orch-115): as amdgpu, the first IB's request puts a cache sync before the job's IBs
        if (ib.flags & ~static_cast<uint32_t>(PHX_AMDGPU_IB_FLAG_PREAMBLE | PHX_AMDGPU_IB_FLAG_PREEMPT |
                                              PHX_AMDGPU_IB_FLAG_TC_WB_NOT_INVALIDATE | PHX_AMDGPU_IB_FLAG_EMIT_MEM_SYNC))
            return kIOReturnBadArgument;
        if (!ibCovered(ib.va_start, ib.ib_bytes))
            return kIOReturnBadArgument;
    }

    Bo *fb = nullptr;
    if (h.flags & PHXN_CS_HAS_FENCE) {
        fb = findBo(h.fence_handle);
        if (!fb)
            return kIOReturnNotFound;
        if (!fb->kva || (h.fence_offset & 7) || static_cast<uint64_t>(h.fence_offset) + 8 > fb->size)
            return kIOReturnBadArgument;   // the kernel writes the fence: not into a host import
    } else if (h.fence_handle || h.fence_offset) {
        return kIOReturnBadArgument;
    }

    if (owner->gpuReady()) {
        // E8: real execution on the adopted compute queue, IBs run in VMID 8
        uint64_t va[PHXN_MAX_IBS];
        uint32_t dw[PHXN_MAX_IBS];
        for (uint32_t i = 0; i < h.num_ibs; i++) {
            phxn_cs_ib ib;
            bcopy(in + sizeof(h) + i * sizeof(ib), &ib, sizeof(ib));
            va[i] = ib.va_start & kVaMask;
            dw[i] = ib.ib_bytes / 4;
        }
        // log the IBs RADV sends (first 96 dwords each) for bring-up: a client's first submissions only, as every
        // WindowServer frame dumped its IBs and the log held nothing else (2026-10-20)
        if (owner->debugEnabled() && emitted < 4) {
            for (uint32_t i = 0; i < h.num_ibs; i++) {
                for (int m = 0; m < kMaxMaps; m++) {
                    if (!maps[m].used || maps[m].dead || va[i] < maps[m].va || va[i] >= maps[m].va + maps[m].size)
                        continue;
                    Bo *bo = findBo(maps[m].handle);
                    if (!bo || !bo->kva)
                        break;
                    const uint32_t *d = reinterpret_cast<const uint32_t *>(bo->kva + maps[m].off + (va[i] - maps[m].va));
                    const uint32_t cnt = dw[i] < 96 ? dw[i] : 96;
                    for (uint32_t j = 0; j < cnt; j += 8)
                        IOLog("PhxIB %u.%u +%02x: %08x %08x %08x %08x %08x %08x %08x %08x\n", (unsigned)(emitted + 1), i, j,
                              d[j], j + 1 < cnt ? d[j + 1] : 0, j + 2 < cnt ? d[j + 2] : 0, j + 3 < cnt ? d[j + 3] : 0,
                              j + 4 < cnt ? d[j + 4] : 0, j + 5 < cnt ? d[j + 5] : 0, j + 6 < cnt ? d[j + 6] : 0,
                              j + 7 < cnt ? d[j + 7] : 0);
                    break;
                }
            }
        }
        flushBos();
        uint64_t seq = 0;
        phxn_cs_ib ib0;
        bcopy(in + sizeof(h), &ib0, sizeof(ib0));
        if (!ensureVmid())
            return kIOReturnNoResources;
        const IOReturn r = owner->gpuSubmit(vmid, ib0.ip_type == PHX_AMDGPU_HW_IP_GFX, va, dw, h.num_ibs, &seq,
                                            (ib0.flags & PHX_AMDGPU_IB_FLAG_EMIT_MEM_SYNC) != 0);
        if (r != kIOReturnSuccess)
            return r;
        lastSeq = seq;
        emitted = seq;   // externalMethod already holds `lock`
        if (fb) {
            pendFenceHandle = h.fence_handle;
            pendFenceOffset = h.fence_offset;
            pendFenceSeq = seq;
        }
        a->scalarOutput[0] = seq;
        return kIOReturnSuccess;
    }
    // E1: no GPU behind the call; the submission retires at once, as in the mock.
    const uint64_t seq = ++emitted;
    if (fb)
        bcopy(&seq, fb->kva + h.fence_offset, sizeof(seq));
    a->scalarOutput[0] = seq;
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doDbgSmu(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 2, 2, 0, 0) || a->scalarInput[1] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    switch (a->scalarInput[0]) {
    case PHX_PPSMC_TestMessage:
    case PHX_PPSMC_GetPmfwVersion:
    case PHX_PPSMC_GetDriverIfVersion:
    case PHX_PPSMC_GetEnabledSmuFeatures:
    case PHX_PPSMC_AllowGfxOff:
    case PHX_PPSMC_DisallowGfxOff:
    case PHX_PPSMC_EnableGfxImu:
    case PHX_PPSMC_GetGfxclkFrequency:
    case PHX_PPSMC_GetFclkFrequency:
    case PHX_PPSMC_SetHardMinGfxClk:
    case PHX_PPSMC_SetSoftMaxGfxClk:
    case PHX_PPSMC_SetHardMinFclkByFreq:
    case PHX_PPSMC_SetSoftMaxFclkByFreq:
    case PHX_PPSMC_SetHardMinSocclkByFreq:
    case PHX_PPSMC_SetSoftMaxSocclkByFreq:
        break;
    default:
        return kIOReturnNotPermitted;
    }
    uint32_t resp = 0, after = 0;
    IOReturn r = owner->smuMessage(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(a->scalarInput[1]),
                                   &resp, &after);
    a->scalarOutput[0] = resp;
    a->scalarOutput[1] = after;
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgPspRing(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 2, 4, 0, 0))
        return kIOReturnBadArgument;
    uint64_t out[4] = {0, 0, 0, 0};
    IOReturn r = owner->pspRing(static_cast<uint32_t>(a->scalarInput[0]), a->scalarInput[1], out);
    for (int i = 0; i < 4; i++)
        a->scalarOutput[i] = out[i];
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgVramRead(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (a->scalarInputCount != 2 || a->scalarOutputCount != 0 || a->structureInputSize != 0)
        return kIOReturnBadArgument;
    uint64_t off = a->scalarInput[0], count = a->scalarInput[1];
    if (count < 1 || count > 256 || off > 0xFFFFFFFFull || a->structureOutputSize != count * 4)
        return kIOReturnBadArgument;
    return owner->vramRead(static_cast<uint32_t>(off), static_cast<uint32_t>(count),
                           static_cast<uint32_t *>(a->structureOutput));
}

IOReturn IOAccelPhxNativeClient::doDbgPspSubmit(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 1, 4, 0, 0) || a->scalarInput[0] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    uint64_t out[4] = {0, 0, 0, 0};
    IOReturn r = owner->pspSubmit(static_cast<uint32_t>(a->scalarInput[0]), out);
    for (int i = 0; i < 4; i++)
        a->scalarOutput[i] = out[i];
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgFwStage(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (a->scalarInputCount != 1 || a->scalarOutputCount != 0 || a->structureOutputSize != 0)
        return kIOReturnBadArgument;
    if (a->structureInputDescriptor || !a->structureInput || a->structureInputSize == 0 ||
        a->structureInputSize > 4096 || a->scalarInput[0] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    return owner->fwStage(static_cast<uint32_t>(a->scalarInput[0]), a->structureInput, a->structureInputSize);
}

IOReturn IOAccelPhxNativeClient::doDbgLoadIpFw(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 3, 4, 0, 0) || a->scalarInput[0] > 0xFFFFFFFFull || a->scalarInput[1] > 0xFFFFFFFFull ||
        a->scalarInput[2] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    uint64_t out[4] = {0, 0, 0, 0};
    IOReturn r = owner->loadIpFw(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(a->scalarInput[1]),
                                 static_cast<uint32_t>(a->scalarInput[2]), out);
    for (int i = 0; i < 4; i++)
        a->scalarOutput[i] = out[i];
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgPspCtl(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 2, 4, 0, 0) || a->scalarInput[0] > 0xFFFFFFFFull || a->scalarInput[1] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    uint64_t out[4] = {0, 0, 0, 0};
    IOReturn r = owner->pspCtl(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(a->scalarInput[1]), out);
    for (int i = 0; i < 4; i++)
        a->scalarOutput[i] = out[i];
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgPspRaw(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 7, 4, 0, 0))
        return kIOReturnBadArgument;
    uint32_t w[6];
    for (int i = 0; i < 6; i++)
        w[i] = static_cast<uint32_t>(a->scalarInput[i + 1]);
    uint64_t out[4] = {0, 0, 0, 0};
    IOReturn r = owner->pspRaw(static_cast<uint32_t>(a->scalarInput[0]), w, out);
    for (int i = 0; i < 4; i++)
        a->scalarOutput[i] = out[i];
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgWriteReg(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 2, 1, 0, 0) || a->scalarInput[0] > 0xFFFFFFFFull || a->scalarInput[1] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    uint32_t rb = 0;
    IOReturn r = owner->writeReg(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(a->scalarInput[1]), &rb);
    a->scalarOutput[0] = rb;
    return r;
}

IOReturn IOAccelPhxNativeClient::doDbgVramWrite(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 2, 0, 0, 0) || a->scalarInput[0] > 0xFFFFFFFFull || a->scalarInput[1] > 0xFFFFFFFFull)
        return kIOReturnBadArgument;
    return owner->vramWrite(static_cast<uint32_t>(a->scalarInput[0]), static_cast<uint32_t>(a->scalarInput[1]));
}

IOReturn IOAccelPhxNativeClient::doDbgDoorbell(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 3, 0, 0, 0))
        return kIOReturnBadArgument;
    return owner->doorbellWrite(a->scalarInput[0], a->scalarInput[1] | (a->scalarInput[2] << 32));
}

IOReturn IOAccelPhxNativeClient::doDbgSysMem(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 3, 2, 0, 0))
        return kIOReturnBadArgument;
    return owner->sysMem(a->scalarInput[0], a->scalarInput[1], a->scalarInput[2], &a->scalarOutput[0], &a->scalarOutput[1]);
}

IOReturn IOAccelPhxNativeClient::doDbgAdoptQueue(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 6, 0, 0, 0))
        return kIOReturnBadArgument;
    return owner->adoptQueue(a->scalarInput);
}

IOReturn IOAccelPhxNativeClient::doDbgClaim(IOExternalMethodArguments *a) {
    if (!owner->debugEnabled())
        return kIOReturnUnsupported;
    if (!privileged)
        return kIOReturnNotPrivileged;
    if (!shape(a, 1, 0, 0, 0) || a->scalarInput[0] != 1)
        return kIOReturnBadArgument;
    return owner->claimAccel();
}

// Write back and invalidate the CPU caches over every BO: CPU-written data must be in memory before the GPU reads
// it, and the CPU must not read stale lines after the GPU wrote. Coarse: WindowServer's BOs (full-screen surfaces
// among them) made this its hottest loop, hence debug.phxbos_flush.
void IOAccelPhxNativeClient::flushBos() {
    const int mode = gBosFlush;
    if (!mode)
        return;
    uint64_t bytes = 0;
    for (uint32_t h = 1; h < PHXN_MAX_BOS; h++) {
        if (!bos[h].kva)   // host imports: the CPU's own pages, which the GPU reads and writes snooped
            continue;
        const uint8_t *p = bos[h].kva;
        if (mode == 1) {
            for (uint64_t o = 0; o < bos[h].size; o += 64)
                __asm__ __volatile__("clflushopt (%0)" ::"r"(p + o) : "memory");
        } else {
            for (uint64_t o = 0; o < bos[h].size; o += 64)
                __asm__ __volatile__("clflush (%0)" ::"r"(p + o) : "memory");
        }
        bytes += bos[h].size;
    }
    __asm__ __volatile__("mfence" ::: "memory");
    OSAddAtomic64((SInt64)bytes, &gBosFlushBytes);
}

// WindowServer's composite marks for PhxAccel: the swap of a surface marked pending waits in NMXAccel until it is marked
// ready (nvSurfWaitReady), so WindowServer need not wait for each composite itself (commitAndWaitUntilSubmitted held
// its main thread ~1.7 ms a frame, 2026-10-26). They reached NMXAccel through NVIDIA's RM escape before; here the
// accelerator's own entry (callPlatformFunction "nvSurfVram", NVRM_ESC_SURF_DIRTY with the GPU-mark plane bit) takes
// them. The accelerator checks the caller is WindowServer.
struct PhxSurfShareEsc {   // NVRMSurfShareEsc, src/phxaccel/nvrm_surfshare_abi.h (version 2)
    uint32_t version, surfaceID, plane, hClient, hSrcClient, hSrcMemory, status, pad;
    uint64_t size;
};
static_assert(sizeof(PhxSurfShareEsc) == 40, "NVRMSurfShareEsc layout");
IOReturn IOAccelPhxNativeClient::doSurfGpuMark(IOExternalMethodArguments *a) {
    if (!shape(a, 2, 1, 0, 0))
        return kIOReturnBadArgument;
    static IOService *accel;
    static const OSSymbol *fn;
    if (!accel) {
        IOService *s = IOService::copyMatchingService(IOService::serviceMatching("NMXAccel"));
        if (s && !OSCompareAndSwapPtr(nullptr, s, (void *volatile *)&accel))
            s->release();
        if (!accel)
            return kIOReturnNotFound;
    }
    if (!fn) {
        const OSSymbol *f = OSSymbol::withCStringNoCopy("nvSurfVram");
        if (f && !OSCompareAndSwapPtr(nullptr, (void *)f, (void *volatile *)&fn))
            f->release();
        if (!fn)
            return kIOReturnNoMemory;
    }
    PhxSurfShareEsc e{};
    e.version = 2;
    e.surfaceID = static_cast<uint32_t>(a->scalarInput[0]);
    e.plane = 0x80000000u | (a->scalarInput[1] ? 1u : 0u);   // NVRM_SS_PLANE_GPU_MARK | pending
    e.status = 0x80000002u;                                    // NVRM_SS_OFF unless the accelerator answers
    const IOReturn r = accel->callPlatformFunction(fn, false, &e, task, reinterpret_cast<void *>(0xE3), nullptr);   // NVRM_ESC_SURF_DIRTY
    a->scalarOutput[0] = r == kIOReturnSuccess ? e.status : 0x80000002u;
    return kIOReturnSuccess;
}

IOReturn IOAccelPhxNativeClient::doWaitSeq(IOExternalMethodArguments *a) {
    if (!hello || !owner->dmaSafe())
        return kIOReturnNotReady;
    if (!shape(a, 3, 3, 0, 0))
        return kIOReturnBadArgument;
    IOLockLock(lock);
    if (closing) {
        IOLockUnlock(lock);
        return kIOReturnNotReady;
    }
    uint64_t target = a->scalarInput[0];
    const uint64_t em = emitted;
    IOLockUnlock(lock);
    if (target == PHXN_SEQ_LAST)
        target = em;
    if (target > em)
        return kIOReturnBadArgument;
    if (owner->gpuReady()) {
        // E8: poll the RELEASE_MEM fence the adopted queue writes after each submission
        uint64_t timeout = a->scalarInput[1];
        if (timeout > PHXN_WAIT_CAP_NS)
            timeout = PHXN_WAIT_CAP_NS;
        uint64_t retired = owner->gpuRetired();
        for (uint64_t waited = 0; retired < target && waited < timeout && owner->dmaSafe(); ) {
            if (waited < 1000000ull) {
                // Short wait (< 1 ms): fast poll with 50 us delay for low latency
                IODelay(50);
                waited += 50000ull;
            } else {
                // Extended wait (>= 1 ms): yield CPU to scheduler to avoid starving WindowServer & system threads
                IOSleep(1);
                waited += 1000000ull;
            }
            retired = owner->gpuRetired();
        }
        if (!owner->dmaSafe())
            return kIOReturnNotReady;
        if (retired >= target) {
            // drop CPU cache lines so the CPU sees what the GPU wrote; under the lock, as another thread of the same
            // client (WindowServer) freed a BO mid-flush and the walk dereferenced its NULL descriptor (panic 2026-10-20)
            IOLockLock(lock);
            if (closing) {
                IOLockUnlock(lock);
                return kIOReturnNotReady;
            }
            flushBos();
            if (pendFenceSeq && pendFenceSeq <= retired) {
                Bo *fb = findBo(pendFenceHandle);
                if (fb && fb->kva && pendFenceOffset + 8 <= fb->size)
                    bcopy(&pendFenceSeq, fb->kva + pendFenceOffset, 8);
                pendFenceSeq = 0;
            }
            IOLockUnlock(lock);
        }
        a->scalarOutput[0] = retired < target;
        a->scalarOutput[1] = retired;
        a->scalarOutput[2] = em;
        return kIOReturnSuccess;
    }
    a->scalarOutput[0] = 0;   // not busy: E1 retires every submission at once
    a->scalarOutput[1] = em;
    a->scalarOutput[2] = em;
    return kIOReturnSuccess;
}
