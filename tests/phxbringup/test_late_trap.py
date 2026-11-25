#!/usr/bin/env python3
"""orch-115 (roadmap step 2): the B-54 late-write trap (src/phxbringup/phx_late_trap.h) on fake buffers.

A held buffer is filled with the pattern and flushed; an intact one is released only after the hold time (or at once
with force) and counted as checked; a late write (here: only byte 3, BGRA's alpha, of one word, as B-54's corruption)
is reported once with its first changed offset and value, and the buffer is never released; what does not fit (slots,
budget, size, no kernel view) is skipped and counted. The driver's integration is checked in the source: the tick
sweeps, a hit stops GPU work, the counters are registered. No kext, no GPU.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src/phxbringup/PhxBringup.cpp').read_text()

HARNESS = r'''
#include "phx_late_trap.h"
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
using namespace phxlate;
static int flushes, cases;
static std::vector<void *> released;
struct Hit { uint64_t off; uint32_t got; int pid; };
static std::vector<Hit> hits;
static auto flush = [](const void *) { flushes++; };
static auto rel = [](void *md) { released.push_back(md); };
static bool dmaUnsafe;   // what the driver's failDma sets from report(), and canRelease() reads
static auto rep = [](const Entry &x, uint64_t off, uint32_t got) { hits.push_back({off, got, x.pid}); dmaUnsafe = true; };
static auto ok = [] { return !dmaUnsafe; };
int main() {
    static Trap t; static uint8_t buf[3][65536];
    int md[80];
    {   // intact: held until the hold time, then released and counted; force releases early
        t = Trap{}; released.clear(); flushes = 0; dmaUnsafe = false;
        assert(take(t, &md[0], buf[0], 65536, 41, 7, 1000, flush) && t.bytes == 65536 && flushes == 1024);
        for (uint64_t o = 0; o < 65536; o += 4) assert(*(uint32_t *)(buf[0] + o) == pattern(o));
        assert(sweep(t, 1000 + kHoldNs - 1, false, flush, rel, rep, ok) == 0 && released.empty());
        assert(sweep(t, 1000 + kHoldNs, false, flush, rel, rep, ok) == 1 && released.size() == 1 && released[0] == &md[0]);
        assert(t.bytes == 0 && t.checkedPages == 16 && t.hits == 0 && hits.empty());
        assert(take(t, &md[1], buf[1], 8192, 42, 8, 5, flush));
        assert(sweep(t, 6, true, flush, rel, rep, ok) == 1 && released.back() == &md[1] && t.bytes == 0); ++cases; }
    {   // a late write: only byte 3 (alpha) of one word changes; reported once, never released, bytes stay held
        t = Trap{}; released.clear(); hits.clear(); dmaUnsafe = false;
        assert(take(t, &md[2], buf[2], 65536, 77, 9, 0, flush));
        buf[2][0x1234 + 3] ^= 0xFF;
        assert(sweep(t, kHoldNs, false, flush, rel, rep, ok) == 0 && released.empty());
        assert(hits.size() == 1 && hits[0].off == 0x1234 && hits[0].pid == 77);
        assert(hits[0].got == (pattern(0x1234) ^ 0xFF000000u) && t.hits == 1 && t.bytes == 65536);
        assert(sweep(t, 10 * kHoldNs, true, flush, rel, rep, ok) == 0 && hits.size() == 1 && released.empty()); ++cases; }
    for (int order = 0; order < 2; order++) {   // orch-116: one late write keeps every held buffer, whatever the slot order
        t = Trap{}; released.clear(); hits.clear(); dmaUnsafe = false;
        assert(take(t, &md[10], buf[0], 4096, 1, 10, 0, flush) && take(t, &md[11], buf[1], 4096, 2, 11, 0, flush));
        buf[order][0x40 + 3] ^= 0x80;                       // the corrupted one is slot 0, then slot 1
        assert(sweep(t, kHoldNs, false, flush, rel, rep, ok) == 0 && released.empty() && hits.size() == 1);
        assert(hits[0].pid == (order == 0 ? 1 : 2) && t.bytes == 8192);
        assert(sweep(t, 10 * kHoldNs, true, flush, rel, rep, ok) == 0 && released.empty());   // force too, DMA unsafe
        ++cases; }
    {   // DMA already unsafe (an earlier stop): nothing held goes back, not even with force; nothing is reported
        t = Trap{}; released.clear(); hits.clear(); dmaUnsafe = true;
        assert(take(t, &md[12], buf[2], 4096, 3, 12, 0, flush));
        assert(sweep(t, kHoldNs, true, flush, rel, rep, ok) == 0 && released.empty() && hits.empty() && t.bytes == 4096);
        dmaUnsafe = false; assert(sweep(t, kHoldNs, true, flush, rel, rep, ok) == 1); ++cases; }
    {   // what does not fit is skipped and counted: no view, zero, unaligned, over budget, budget full, slots full
        t = Trap{}; dmaUnsafe = false;
        assert(!take(t, &md[3], nullptr, 4096, 1, 1, 0, flush) && !take(t, &md[3], buf[0], 0, 1, 1, 0, flush));
        assert(!take(t, &md[3], buf[0], 4094, 1, 1, 0, flush) && !take(t, nullptr, buf[0], 4096, 1, 1, 0, flush));
        uint8_t *big = (uint8_t *)malloc(kBudget + 4096);
        assert(!take(t, &md[3], big, kBudget + 4096, 1, 1, 0, flush));
        assert(t.skippedPages == 1 + 0 + 1 + 1 + (kBudget + 4096) / 4096 && t.bytes == 0);
        assert(take(t, &md[4], big, kBudget - 4096, 1, 1, 0, flush) && !take(t, &md[5], buf[0], 8192, 1, 1, 0, flush));
        assert(take(t, &md[6], big + kBudget - 4096, 4096, 1, 1, 0, flush) && t.bytes == kBudget);
        t = Trap{};
        static uint8_t small[kSlots + 1][64];
        for (uint32_t i = 0; i < kSlots; i++) assert(take(t, &md[i % 80], small[i], 64, 1, i, 0, flush));
        assert(!take(t, &md[0], small[kSlots], 64, 1, 0, 0, flush) && t.skippedPages == 1);
        assert(sweep(t, kHoldNs, false, flush, rel, rep, ok) == kSlots && t.bytes == 0);
        assert(take(t, &md[0], small[kSlots], 64, 1, 0, 0, flush));   // slots come back
        free(big); ++cases; }
    printf("PASS: %d late-trap scenarios (fill, hold, release, alpha-byte late write kept and reported, bounds)\n", cases);
    return 0;
}
'''


def source_checks():
    bad = []
    tick = SRC[SRC.index('void PhxBringup::hangTick('):]
    tick = tick[:tick.index('\n}\n')]
    if 'me->lateTrapSweep(false);' not in tick:
        bad.append('the 500 ms tick does not sweep the trap')
    sweep = SRC[SRC.index('void PhxBringup::lateTrapSweep(bool force) {'):]
    sweep = sweep[:sweep.index('\n}\n')]
    report = sweep[sweep.index('[&](const phxlate::Entry &x'):]
    if 'failDma(0, "late write into a released buffer (B-54 trap)");' not in report[:report.index('},')]:
        bad.append('a hit does not stop GPU work at once (inside report)')
    if '[&]() { return dmaSafe(); }' not in sweep:
        bad.append('the sweep releases without asking dmaSafe()')
    if 'fltEvent(kFltEvHang + 13, x.handle, x.size, age);' not in sweep:
        bad.append('the flight record lacks the size and the age of the changed buffer')
    for name in ('phx_late_checked_pages', 'phx_late_skipped_pages', 'phx_late_hits', 'phx_late_held_bytes', 'phx_late_last'):
        if SRC.count('sysctl_register_oid(&sysctl__debug_%s)' % name) != 1 or SRC.count('sysctl_unregister_oid(&sysctl__debug_%s)' % name) != 1:
            bad.append('%s is not registered and unregistered once' % name)
    stop = SRC[SRC.index('void PhxBringup::stop(IOService *provider) {'):]
    if 'lateTrapSweep(true);' not in stop[:stop.index('\n}\n')]:
        bad.append('stop() does not release the intact held buffers')
    return bad


def main():
    bad = source_checks()
    for b in bad:
        print('source:', b)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'trap.cpp', Path(d) / 'trap'
        c.write_text(HARNESS)
        subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                        '-I', str(ROOT / 'src/phxbringup'), str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-2000:], end='')
        return 1 if (r.returncode or bad) else 0


if __name__ == '__main__':
    sys.exit(main())
