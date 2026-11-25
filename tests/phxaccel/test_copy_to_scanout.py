#!/usr/bin/env python3
"""orch-126: the old CPU copy path (nvAccelCopyToScanout in src/phxaccel/accel/nvrm-accel.cpp), compiled from the
source with fakes, under the same rules as the display pipe: no store into the panel while a dead WindowServer's GPU
work may run, and the drain generation read before the writers' lock is checked again once it is held.

A WindowServer change while the copy waits for the writers' lock leaves the panel buffer and the CPU copy counter
unchanged and releases the writers; a drain already pending refuses before anything is asked; a normal copy lands and
counts once. nvSurfDrained / nvSurfStillClear are modelled here (test_surface_wait compiles the real ones). No kext.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
NV = (ROOT / 'src/phxaccel/accel/nvrm-accel.cpp').read_text()


def extract():
    a = NV.index('static bool nvAccelCopyToScanout(IOAccelResource2 *res)\n{')
    b = NV.index('\n}\n', a) + 3
    return NV[a:b]


HARNESS = r'''
#include "phx_scanout_writer.h"
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <functional>
#include <vector>
typedef int64_t SInt64; typedef int IOReturn;
#define kIOReturnSuccess 0
static void OSAddAtomic64(SInt64 v, SInt64 *p) { *p += v; }
static int logs; static int nvFlipWhy;
#define ALOG(...) do { logs++; } while (0)
#define NVFLIPWHY(...) do { nvFlipWhy++; } while (0)
#define NVSCANOUT_COPY_MAX 120
static unsigned nvScanoutCopies = 0;
static unsigned gNvHeadsPiped = 1;
static SInt64 gCntIopCpuCopies, gCntIopDrainSkip;
#define NVRM_VRAM_ABI_VERSION 3
#define NVRM_VRAM_SCANOUT_WRITE 4
struct NVRMVramRequest { unsigned version, flags; void *kva; unsigned pitch, height; unsigned long long phys; };
struct IOService {};
struct NVAccel {
    static NVAccel *gAccel;
    IOService *fFB = nullptr; int asks = 0, dones = 0;
    std::vector<uint32_t> panel = std::vector<uint32_t>(64 * 16, 0);
    IOReturn askFramebufferForScanout(NVRMVramRequest *q) { asks++; q->kva = panel.data(); q->pitch = 256; q->height = 16; q->phys = 0x440000000ull; return 0; }
    void doneFramebufferScanout(IOService *) { dones++; }
};
NVAccel *NVAccel::gAccel;
struct NVScanoutHold {
    NVAccel *a = nullptr; IOService *fb = nullptr; bool held = false;
    ~NVScanoutHold() { if (held && a) a->doneFramebufferScanout(fb); }
};
struct NVVidMemory { void *fKva; unsigned long long fBytes; };
struct IOAccelResource2 { unsigned char raw[0x100]; NVVidMemory vm; };
static NVVidMemory *nvres_vidmem(IOAccelResource2 *r) { return &r->vm; }
// the drain state as nvSurfMark / nvSurfDrained / nvSurfStillClear keep it
static int drain; static unsigned gen;
static bool nvSurfDrained(NVAccel *, unsigned *g) { *g = gen; return !drain; }
static bool nvSurfStillClear(unsigned g) { return !drain && gen == g; }
static void wsChange() { drain = 1; gen++; }              // a new WindowServer after one that left marks
// the writers' lock; onLock runs while the caller waits for it
static std::function<void()> onLock;
struct L { int held = 0; bool lock() { if (onLock) { auto f = onLock; onLock = nullptr; f(); } assert(!held); held = 1; return true; }
           void unlock() { assert(held); held = 0; } };
static PhxScanoutWriters<L> gIopWriters;
%s
int main() {
    int cases = 0;
    static NVAccel acc; static IOService fb; acc.fFB = &fb; NVAccel::gAccel = &acc;
    static IOAccelResource2 res; static uint32_t src[64 * 16];
    for (unsigned i = 0; i < 64 * 16; i++) src[i] = 0xA5000000u | i;
    *(unsigned short *)(res.raw + 0xb0) = 64; *(unsigned short *)(res.raw + 0xb2) = 16; *(unsigned *)(res.raw + 0xb8) = 256;
    res.vm = NVVidMemory{src, sizeof src};
    auto panelZero = [] { for (uint32_t v : NVAccel::gAccel->panel) if (v) return false; return true; };
    {   // the WindowServer changes while the copy waits for the writers' lock: no store, no count, writers released
        onLock = [] { wsChange(); };
        assert(!nvAccelCopyToScanout(&res) && panelZero() && gCntIopCpuCopies == 0 && gCntIopDrainSkip == 1);
        assert(!gIopWriters.lock.held && gIopWriters.begin()); gIopWriters.end(false);
        assert(acc.dones == acc.asks && nvScanoutCopies == 0); ++cases; }
    {   // a drain already pending: refused before the framebuffer is asked
        const int asks = acc.asks;
        assert(!nvAccelCopyToScanout(&res) && panelZero() && gCntIopCpuCopies == 0 && gCntIopDrainSkip == 2 && acc.asks == asks);
        ++cases; }
    {   // drained: the frame lands once and counts once
        drain = 0;
        assert(nvAccelCopyToScanout(&res) && !memcmp(acc.panel.data(), src, sizeof src) && gCntIopCpuCopies == 1);
        assert(!gIopWriters.lock.held && nvScanoutCopies == 1 && acc.dones == acc.asks); ++cases; }
    printf("PASS: %%d copyToScanout scenarios (WindowServer change while waiting for the writers: panel and counter unchanged)\n", cases);
    return 0;
}
'''


def main():
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'cts.cpp', Path(d) / 'cts'
        c.write_text(HARNESS % extract())
        subprocess.run(['clang++', '-std=c++17', '-O1', '-Wall', '-Wno-unused-function', '-fsanitize=address,undefined',
                        '-I', str(ROOT / 'src/phxaccel/accel'), str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-2000:], end='')
        return r.returncode


if __name__ == '__main__':
    sys.exit(main())
