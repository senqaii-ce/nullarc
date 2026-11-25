#!/usr/bin/env python3
"""orch-122: one scan-out writer at a time, and none after an uncertain GPU copy (src/phxaccel/accel/phx_scanout_writer.h).

Two writer threads (two processes' frames): a CPU writer and a GPU writer whose copy times out. Writers never overlap;
once the GPU writer ends uncertain, no writer begins again, not even one that was already waiting for the lock. A lock
that cannot be made refuses. The driver's use is checked in the source: the panel copy holds the writers across both its
GPU and CPU copies with no exit in between, the uncertain result locks, and the old CPU copy path takes the same lock.
No kext.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
NV = (ROOT / 'src/phxaccel/accel/nvrm-accel.cpp').read_text()

HARNESS = r'''
#include "phx_scanout_writer.h"
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <mutex>
#include <thread>
struct L { std::mutex m; bool fail = false; bool lock() { if (fail) return false; m.lock(); return true; } void unlock() { m.unlock(); } };
static std::atomic<int> inside, maxInside, afterLock;
static std::atomic<bool> lockedSeen;
int main() {
    int cases = 0;
    {   // two writers: never together; after the uncertain GPU copy nobody writes
        static PhxScanoutWriters<L> w;
        std::thread cpu([] {
            for (int i = 0; i < 200000; i++) {
                if (!w.begin()) continue;
                const int n = ++inside; if (n > maxInside) maxInside = n;
                if (lockedSeen) afterLock++;             // a CPU write that began after the GPU copy went uncertain
                --inside; w.end(false);
            }
        });
        std::thread gpu([] {
            for (int i = 0; i < 2000; i++) {
                if (!w.begin()) continue;
                const int n = ++inside; if (n > maxInside) maxInside = n;
                --inside;
                if (i == 1000) { lockedSeen = true; w.end(true); continue; }   // the fence did not come
                w.end(false);
            }
        });
        cpu.join(); gpu.join();
        assert(maxInside == 1 && afterLock == 0 && w.locked == 1 && !w.begin()); ++cases; }
    {   // a writer already waiting for the lock when the uncertain copy ends is refused
        static PhxScanoutWriters<L> w; std::atomic<int> got{-1};
        assert(w.begin());
        std::thread t([&] { got = w.begin() ? 1 : 0; if (got == 1) w.end(false); });
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        w.end(true); t.join();
        assert(got == 0); ++cases; }
    {   // no lock: refuse
        static PhxScanoutWriters<L> w; w.lock.fail = true; assert(!w.begin() && !w.locked); ++cases; }
    printf("PASS: %d scan-out writer scenarios (exclusive, locked for good after an uncertain GPU copy)\n", cases);
    return 0;
}
'''


def source_checks():
    bad = []
    a = NV.index('    if (!gIopWriters.begin()) { OSAddAtomic64(1, &gCntIopLockedSkip); return kIOReturnSuccess; }')
    e = NV.index('    gIopWriters.end(false);', a)
    region = NV[a:e]
    gpu = region.find('const int g = nvAccelGpuCopy(')
    cpu = region.find('OSAddAtomic64(1, &gCntIopCpuCopies);')
    if gpu < 0 or cpu < 0:
        bad.append('the panel copy does not hold the writers across both copies')
    unc = region[region.find('if (g == kNvGpuUncertain) {'):]
    unc = unc[:unc.index('}')]
    if 'gIopWriters.end(true);' not in unc or 'return kIOReturnSuccess;' not in unc:
        bad.append('an uncertain GPU copy does not lock the writers before returning')
    # the refusal at begin(), the generation recheck (orch-125) and the uncertain exit; each later one releases first
    rets = [l for l in region.split('\n') if 'return' in l]
    if len(rets) != 3 or 'gIopWriters.end(false);' not in rets[1] or 'nvSurfStillClear' not in rets[1]:
        bad.append('another exit between begin() and end() would leave the writers held')
    c = NV[NV.index('if (!gIopWriters.begin()) { NVFLIPWHY('):]
    recheck = c.split('\n')[1]   # orch-126: the generation recheck, which releases the writers before it returns
    if not recheck.strip().startswith('if (!nvSurfStillClear(drainGen)) { gIopWriters.end(false);') or 'return false;' not in recheck:
        bad.append('the old CPU copy path does not recheck the WindowServer generation right after taking the writers')
    c = c[c.index('\n', c.index('\n') + 1):]
    c = c[:c.index('gIopWriters.end(false);')]
    if 'return' in c or 'dp[x] = sp[x];' not in c:
        bad.append('the old CPU copy path does not hold the writers around its stores')
    if 'OSAddAtomic64(1, &gCntIopCpuCopies);' not in c:
        bad.append('the old CPU copy path does not count its frames as CPU copies')
    if 'gIopScanoutLocked' in NV:
        bad.append('the unlocked flag is still used')
    return bad


def main():
    bad = source_checks()
    for b in bad:
        print('source:', b)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'w.cpp', Path(d) / 'w'
        c.write_text(HARNESS)
        subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-fsanitize=thread', '-I', str(ROOT / 'src/phxaccel/accel'),
                        str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-2000:], end='')
        return 1 if (r.returncode or bad) else 0


if __name__ == '__main__':
    sys.exit(main())
