#!/usr/bin/env python3
"""orch-122: the producer wait (nvSurfMark / nvSurfWaitReady in src/phxaccel/accel/nvrm-accel.cpp), compiled from the
source with a fake clock and lock.

A surface marked pending whose composite does not finish within the wait is reported not ready, and its mark stays: the
next frame of the same surface is not ready either, until WindowServer's real completion mark. A completion during the
wait wakes it; an unmarked surface is ready at once; with the marks switched off everything is ready. The panel copy
skips a frame that is not ready (checked in the source). No kext.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
NV = (ROOT / 'src/phxaccel/accel/nvrm-accel.cpp').read_text()


def extract():
    a = NV.index('static int gSurfGpuOn = 1;')
    b = NV.index('static bool nvSurfStillClear(unsigned gen)\n{')
    b = NV.index('\n}\n', b) + 3
    code = NV[a:b]
    return code


HARNESS = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <cstring>
typedef int64_t SInt64;
struct IOLock { int held = 0; };
static IOLock *IOLockAlloc() { return new IOLock; }
static void IOLockFree(IOLock *l) { delete l; }
static bool OSCompareAndSwapPtr(void *o, void *n, void *volatile *p) { if (*p != o) return false; *p = n; return true; }
static void IOLockLock(IOLock *l) { assert(!l->held); l->held = 1; }
static void IOLockUnlock(IOLock *l) { assert(l->held); l->held = 0; }
static void OSAddAtomic64(SInt64 v, SInt64 *p) { *p += v; }
static uint64_t now;                       // the fake clock, in ns (absolute time == ns)
static std::function<void()> during;       // runs inside the next sleep (a completion arriving while the swap waits)
static int sleeps, wakeups;
static uint64_t mach_absolute_time() { return now; }
enum { kMillisecondScale = 1000000 };
static void clock_interval_to_deadline(uint32_t n, uint32_t scale, uint64_t *d) { *d = now + (uint64_t)n * scale; }
static void absolutetime_to_nanoseconds(uint64_t t, uint64_t *ns) { *ns = t; }
#define THREAD_UNINT 0
static int IOLockSleepDeadline(IOLock *l, void *, uint64_t deadline, int) {
    sleeps++;
    IOLockUnlock(l);
    if (during) { auto f = during; during = nullptr; now += 5000000; f(); }
    else now = deadline;
    IOLockLock(l);
    return 0;
}
static void IOLockWakeup(IOLock *, void *, bool) { wakeups++; }
#define bzero(p, n) memset(p, 0, n)
#define kIOReturnSuccess 0
#define kIOReturnNotReady ((int)0xe00002d8)
#define PHX_DC_ABI_VERSION 1u
#define PHX_DC_FN_SEQ "phxGpuSeq"
typedef int IOReturn;
struct PhxDisplayCopyRequest { unsigned int version, status; unsigned long long scanoutPhys; unsigned int width, height, dstPitch, srcPitch; void *src; unsigned long long srcBytes; };
struct IOService {};
struct NVAccel { IOService *pb; };
static uint64_t issued, retired; static bool seqFail; static int seqCalls;
static IOLock *gSurfPendLockFwd();
static IOService *nvAccelPhxBringup(NVAccel *a) { return a->pb; }
static IOReturn nvAccelDcCall(IOService *, const char *name, PhxDisplayCopyRequest *r) {
    assert(!strcmp(name, PHX_DC_FN_SEQ) && r->version == PHX_DC_ABI_VERSION);
    assert(!gSurfPendLockFwd()->held && "PhxBringup is asked without the marks' lock");
    seqCalls++; if (seqFail) return kIOReturnNotReady;
    r->scanoutPhys = issued; r->srcBytes = retired; return kIOReturnSuccess; }
#define ALOG(...) do { logs++; } while (0)
static int logs;
%s
static IOLock *gSurfPendLockFwd() { return gSurfPendLock; }
int main() {
    int cases = 0;
    {   // orch-124: no lock: marks refused at the escape, a frame with marks on is not ready
        assert(!nvSurfWaitReady(5) && nvSurfWaitReady(0));
        nvSurfMark(5, true, 88);                                // ignored, nothing to record it in
        nvSurfInit(); assert(gSurfPendLock && gSurfGpuOn == 1); ++cases; }
    const int WS = 88;   // WindowServer's pid
    {   // a composite that does not finish: not ready, the mark stays, the next frame is not ready either
        nvSurfMark(7, true, WS);
        assert(!nvSurfWaitReady(7) && gCntSurfTimeouts == 1 && now == 100000000);
        assert(!nvSurfWaitReady(7) && gCntSurfTimeouts == 2 && "the next frame of a still-running surface");
        nvSurfMark(7, false, WS);                                   // WindowServer's real completion
        assert(nvSurfWaitReady(7) && gCntSurfTimeouts == 2 && wakeups == 1); ++cases; }
    {   // the completion arrives during the wait: woken, ready, counted as a wait
        nvSurfMark(8, true, WS); during = [] { nvSurfMark(8, false, WS); };
        const SInt64 w = gCntSurfWaits;
        assert(nvSurfWaitReady(8) && gCntSurfWaits == w + 1 && gSurfWaitMaxUs >= 5000); ++cases; }
    {   // unmarked, id 0, marks switched off: ready at once, no sleep
        const int s0 = sleeps;
        assert(nvSurfWaitReady(9) && nvSurfWaitReady(0) && sleeps == s0);
        nvSurfMark(10, true, WS); gSurfGpuOn = 0; assert(nvSurfWaitReady(10) && sleeps == s0); gSurfGpuOn = 1;
        nvSurfMark(10, false, WS); ++cases; }
    {   // a surface marked again while pending keeps one mark; one completion clears it
        nvSurfMark(11, true, WS); nvSurfMark(11, true, WS); nvSurfMark(11, false, WS);
        assert(nvSurfWaitReady(11)); ++cases; }
    {   // orch-123: a full table keeps every mark; the untracked surface (and any not in the table) is not ready
        for (unsigned id = 100; id < 100 + kSurfSlots; id++) nvSurfMark(id, true, WS);
        nvSurfMark(500, true, WS);                                       // no room
        assert(gCntSurfOverflow == 1 && gSurfUntracked == 1 && logs == 1);
        for (unsigned id = 100; id < 100 + kSurfSlots; id++) { bool in = false;
            for (unsigned i = 0; i < kSurfSlots; i++) in |= gSurfPend[i].id == id; assert(in && "no pending mark dropped"); }
        const int s0 = sleeps;
        assert(!nvSurfWaitReady(500) && !nvSurfWaitReady(501) && sleeps == s0);   // untracked: skipped, no wait
        nvSurfMark(100, false, WS); assert(!nvSurfWaitReady(100));                 // done, but tracking is lost
        nvSurfMark(501, true, WS); nvSurfMark(502, true, WS); assert(gCntSurfOverflow == 2 && logs == 1);
        ++cases; }
    {   // a ready mark from another process is ignored; a new WindowServer drops the old marks and lost tracking
        nvSurfMark(101, false, 4242); bool in = false;
        for (unsigned i = 0; i < kSurfSlots; i++) in |= gSurfPend[i].id == 101;
        assert(in);
        const int w0 = wakeups;
        nvSurfMark(900, true, WS + 1);
        assert(gSurfUntracked == 0 && wakeups == w0 + 1 && gSurfPendPid == WS + 1);
        unsigned n = 0; for (unsigned i = 0; i < kSurfSlots; i++) n += gSurfPend[i].id != 0;
        assert(n == 1 && gSurfDrain == 1 && !nvSurfWaitReady(101));   // the old marks went: not ready until drained
        { static IOService pbs; NVAccel acc{&pbs}; unsigned g = 0; assert(nvSurfDrained(&acc, &g)); }   // 0 issued, 0 retired
        assert(nvSurfWaitReady(101) && nvSurfWaitReady(500));
        nvSurfMark(900, false, WS + 1); assert(nvSurfWaitReady(900)); ++cases; }
    {   // orch-124: a new WindowServer after one that left marks: frames wait until everything issued then has retired
        static IOService pbs; NVAccel acc{&pbs}, none{nullptr}; unsigned g = 0;
        nvSurfMark(950, true, 300);                             // WindowServer 300 dies with surface 950 pending
        assert(nvSurfDrained(&acc, &g) && gSurfDrain == 0);
        issued = 500; retired = 480;
        nvSurfMark(960, true, 301);                             // its successor
        assert(gSurfDrain == 1);
        assert(!nvSurfDrained(&none, &g) && "no PhxBringup: nothing is known");
        seqFail = true; assert(!nvSurfDrained(&acc, &g) && !gSurfDrainHave); seqFail = false;
        assert(!nvSurfDrained(&acc, &g) && gSurfDrainHave && gSurfDrainSeq == 500);
        issued = 520; retired = 499; assert(!nvSurfDrained(&acc, &g) && gSurfDrainSeq == 500);   // the target stays fixed
        retired = 500; assert(nvSurfDrained(&acc, &g) && gSurfDrain == 0 && logs >= 2);
        const int c0 = seqCalls; assert(nvSurfDrained(&acc, &g) && seqCalls == c0);              // not asked again
        nvSurfMark(960, false, 301);
        nvSurfMark(970, true, 302);                             // 301 left nothing: no wait
        assert(gSurfDrain == 0 && nvSurfDrained(&acc, &g));
        nvSurfMark(970, false, 302);
        for (unsigned id = 2000; id < 2000 + kSurfSlots + 1; id++) nvSurfMark(id, true, 302);   // full table
        for (unsigned id = 2000; id < 2000 + kSurfSlots; id++) nvSurfMark(id, false, 302);      // all tracked done
        issued = 600; retired = 590; nvSurfMark(3000, true, 303);   // successor of one that lost tracking
        assert(gSurfDrain == 1 && !nvSurfDrained(&acc, &g));
        retired = 600; assert(nvSurfDrained(&acc, &g));
        ++cases; }
    {   // orch-125: the WindowServer changes while a frame waits: the dropped mark does not make the frame ready, and
        // the write grant refuses the generation read before the change, even after the old work has retired
        static IOService pbs; NVAccel acc{&pbs}; unsigned g = 0;
        issued = 700; retired = 700;
        nvSurfMark(4000, true, 400);
        assert(nvSurfDrained(&acc, &g) && nvSurfStillClear(g));
        const unsigned g0 = g;
        issued = 710; retired = 705;                              // the old WindowServer's work still runs
        during = [] { nvSurfMark(4100, true, 401); };             // its successor marks while this frame waits
        assert(!nvSurfWaitReady(4000) && gSurfDrain == 1);
        assert(!nvSurfStillClear(g0) && "no CPU or GPU panel copy for this frame");
        assert(!nvSurfDrained(&acc, &g) && !nvSurfStillClear(g));   // next frames: skipped until 710 retires
        retired = 710; assert(nvSurfDrained(&acc, &g) && nvSurfStillClear(g) && !nvSurfStillClear(g0));
        nvSurfMark(4100, false, 401); ++cases; }
    printf("PASS: %%d producer-wait scenarios (timeout keeps the mark, completion wakes, off and unmarked ready)\n", cases);
    return 0;
}
'''


def source_checks():
    bad = []
    w = NV[NV.index('static bool nvSurfWaitReady(unsigned int id)\n{'):]
    w = w[:w.index('\n}\n')]
    if re.search(r'gSurfPend\[i\]\.id\s*=\s*0', w):
        bad.append('a timed-out wait still clears the pending mark')
    if 'if (!nvSurfWaitReady(s->getSurfaceID())) { OSAddAtomic64(1, &gCntIopNotReadySkip); return kIOReturnSuccess; }' not in NV:
        bad.append('the panel copy does not skip a frame whose producer is not done')
    m = NV[NV.index('static void nvSurfMark(unsigned int id, bool pending, int pid)'):]
    m = m[:m.index('\n}\n')]
    if 'oldest' in m:
        bad.append('a pending mark can still be evicted to make room')
    if 'nvSurfMark(p->surfaceID, (p->plane & 1u) != 0, proc_selfpid());' not in NV:
        bad.append("the marks do not carry WindowServer's pid")
    pt = NV[NV.index('IOReturn NVDisplayPipe::performTransaction('):]
    pt = pt[:pt.index('\n}\n')]
    d = pt.find('if (!nvSurfDrained(a, &drainGen)) { OSAddAtomic64(1, &gCntIopDrainSkip); return kIOReturnSuccess; }')
    w = pt.find('if (!nvSurfWaitReady(s->getSurfaceID()))')
    if d < 0 or w < 0 or d > w or d > pt.find('} else if (s) {'):
        bad.append('the panel copy does not wait for a dead WindowServer\'s GPU work before any frame source')
    b = pt.find('if (!gIopWriters.begin()) {')
    c = pt.find('if (!nvSurfStillClear(drainGen)) { gIopWriters.end(false); OSAddAtomic64(1, &gCntIopDrainSkip); return kIOReturnSuccess; }', b)
    if b < 0 or c < 0 or pt[b:c].count('\n') != 2 or 'nvAccelGpuCopy' in pt[b:c]:
        bad.append('the write grant does not recheck the WindowServer generation right after taking the writers')
    if 'if (!gSurfGpuOn || !gSurfPendLock) return NVRM_SS_OFF;' not in NV:
        bad.append('marks are taken without a lock to record them')
    inst = NV[NV.index('static void nvaccelInstallSysctl(void)\n{'):]
    if not inst[:200].split('\n')[2].strip() == 'nvSurfInit();':
        bad.append('the marks\' lock is not made first when the accelerator installs')
    if 'sysctl_register_oid(&sysctl__debug_nvaccel_surface_gpu_overflow);' not in NV:
        bad.append('the overflow counter is not registered')
    return bad


def main():
    bad = source_checks()
    for b in bad:
        print('source:', b)
    code = extract()
    code = re.sub(r'^SYSCTL_.*$|^NVACCEL_CNT.*$', '', code, flags=re.M)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'sw.cpp', Path(d) / 'sw'
        c.write_text(HARNESS % code)
        subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-Wno-unused-function', '-fsanitize=address,undefined',
                        str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-2000:], end='')
        return 1 if (r.returncode or bad) else 0


if __name__ == '__main__':
    sys.exit(main())
