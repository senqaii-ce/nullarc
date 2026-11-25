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
    b = NV.index('static bool nvSurfWaitReady(unsigned int id)\n{')
    b = NV.index('\n}\n', b) + 3
    code = NV[a:b]
    return code


HARNESS = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <functional>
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
#define ALOG(...) do { logs++; } while (0)
static int logs;
%s
int main() {
    int cases = 0;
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
        assert(n == 1 && nvSurfWaitReady(101) && nvSurfWaitReady(500));
        nvSurfMark(900, false, WS + 1); assert(nvSurfWaitReady(900)); ++cases; }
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
