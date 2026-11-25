#!/usr/bin/env python3
"""Actual setPowerState/adoptQueue/publishGpuStateLocked: when held submissions are released after a sleep.

Every queue frozen by the sleep must be adopted again first. b60/early b61 released them as soon as the gfx queue was
adopted, leaving the compute queue's pre-sleep ring and fence in use (found by Codex in isolation, 2026-11-15).
PHX_RESUME_SOURCE can point at an older snapshot to check that this test rejects it. No GPU access.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('PHX_RESUME_SOURCE', ROOT / 'src/phxbringup/PhxBringup.cpp')).read_text()


def method(signature):
    start = SOURCE.index(signature)
    end = SOURCE.index('{', start) + 1
    depth = 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]


queue_type = SOURCE[SOURCE.index('    struct GpuQueue {'):SOURCE.index('    GpuQueue gq[2]')]
state_block = SOURCE[SOURCE.index('enum : int {\n    kGpuStCompute'):SOURCE.index('static int sysctlGpuState')]
publish = method('void publishGpuStateLocked() const {')

PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <strings.h>
using IOReturn = int;
using SInt32 = int;
struct IOService;
constexpr int kIOReturnSuccess = 0, kIOReturnNotReady = 1, kIOReturnBadArgument = 2, IOPMAckImplied = 0;
constexpr uint32_t kFltEvPower = 6, kFltEvAdopt = 7;
struct IOLock {};
static int wakeups = 0;
static void IOLockLock(IOLock *) {}
static void IOLockUnlock(IOLock *) {}
static void IOLockWakeup(IOLock *, void *, bool) { ++wakeups; }
static void IOLog(const char *, ...) {}
static void IOSleep(int) {}
static int OSIncrementAtomic(volatile SInt32 *p) { return (*p)++; }
static void fltEvent(uint32_t, uint32_t, uint64_t, uint64_t) {}
static bool gWdtSuspended;
static uint64_t gAliveNs;
static volatile SInt32 gVmFaultMode;   // orch-109
static void wdtStop(const char *) {}
STATE_BLOCK
class PhxBringup {
public:
QUEUE_TYPE
    GpuQueue gq[2]{};
    uint64_t gSeq = 5, retiredAtSleep = 0;
    bool isSleeping = false, suspended = false, pmResync = false;
    enum : uint32_t { kFaultUnverified = 0 };
    uint32_t faultMode = 1;   // orch-109: setPowerState marks it unverified
    char resumeEvent = 0;
    IOLock lockObject;
    IOLock *gpuLock = &lockObject, *gfxLock = nullptr;
    bool gfxOffAllowed = false, gfxPgOn = false;
    struct Map {
        uint8_t mem[1 << 16]{};
        uint64_t getVirtualAddress() { return reinterpret_cast<uint64_t>(mem); }
        uint64_t getLength() const { return sizeof mem; }
    } aperture, doorbells;
    Map *fbAper = &aperture, *doorbellMap = &doorbells;
    bool mmio = true;
    uint64_t fbMcBase = 0x8000000000ull, fbAperLen = 1 << 16;
    static constexpr uint32_t kMaxCtx = 2, kNumUserVmids = 8;
    struct VmCtx { uint32_t hw = 0; } vm[kMaxCtx];
    struct HwVmid { uint32_t ctx = 0; uint64_t lastSeq = 0; } hwv[kNumUserVmids];
    struct GfxGuard { explicit GfxGuard(const PhxBringup *) {} };
    bool dmaSafe() const { return true; }
    bool hasQuarantinedVm() const { return false; }
    bool gpuReady() const { return gq[0].ready || gq[1].ready; }
    uint64_t gpuRetired() const { return gSeq; }
    uint64_t gpuRetiredLocked() const { return gSeq; }
    bool reapQuarantined(bool) { return false; }
    void hdpFlush() {}
    void vmFaultSetup() {}
    PUBLISH
    IOReturn setPowerState(unsigned long, IOService *);
    IOReturn adoptQueue(const uint64_t in[6]);
};
'''

TESTS = r'''
static IOReturn adopt(PhxBringup &p, unsigned qi) {
    const uint64_t base = qi ? 0x8000 : 0x1000;
    const uint64_t in[6] = {base, 256, base + 0x1000, qi * 8ull, 0, (base + 0x2000) | qi};
    return p.adoptQueue(in);
}
static int state() { return gGpuState; }
static void reset() { gGpuState = gGpuFreezes = gGpuResumes = 0; wakeups = 0; }
int main() {
    unsigned cases = 0;
    // boot: both adopted, nothing held, no resume counted
    { reset(); PhxBringup p; assert(adopt(p, 0) == 0 && adopt(p, 1) == 0);
      assert(state() == (kGpuStCompute | kGpuStGfx) && !p.suspended && gGpuResumes == 0); ++cases; }
    // sleep then wake without adoption: held, and neither queue counts as adopted
    { reset(); PhxBringup p; adopt(p, 0); adopt(p, 1);
      p.setPowerState(0, nullptr); assert(p.suspended && gGpuFreezes == 1);
      assert(state() == (kGpuStSleeping | kGpuStSuspended));
      p.setPowerState(1, nullptr); assert(p.suspended && state() == kGpuStSuspended); ++cases; }
    // Codex's case: only the gfx queue adopted again -> still held, compute not reported adopted
    { reset(); PhxBringup p; adopt(p, 0); adopt(p, 1); p.setPowerState(0, nullptr); p.setPowerState(1, nullptr);
      const int before = wakeups;
      assert(adopt(p, 1) == 0);
      assert(p.suspended && gGpuResumes == 0 && wakeups == before);
      assert(state() == (kGpuStGfx | kGpuStSuspended));
      assert(adopt(p, 0) == 0);
      assert(!p.suspended && gGpuResumes == 1 && wakeups == before + 1);
      assert(state() == (kGpuStCompute | kGpuStGfx)); ++cases; }
    // the usual order, compute then gfx: released by the second adoption only
    { reset(); PhxBringup p; adopt(p, 0); adopt(p, 1); p.setPowerState(0, nullptr); p.setPowerState(1, nullptr);
      adopt(p, 0); assert(p.suspended && state() == (kGpuStCompute | kGpuStSuspended));
      adopt(p, 1); assert(!p.suspended && gGpuResumes == 1 && state() == (kGpuStCompute | kGpuStGfx)); ++cases; }
    // a GPU that only ever had a gfx queue: adopting it again is the whole GPU
    { reset(); PhxBringup p; adopt(p, 1); p.setPowerState(0, nullptr); p.setPowerState(1, nullptr);
      assert(p.suspended);
      adopt(p, 1); assert(!p.suspended && gGpuResumes == 1 && state() == kGpuStGfx); ++cases; }
    // a second sleep freezes again; resumes are counted per sleep
    { reset(); PhxBringup p; adopt(p, 0); adopt(p, 1);
      for (int i = 0; i < 2; i++) { p.setPowerState(0, nullptr); p.setPowerState(1, nullptr); adopt(p, 0); adopt(p, 1); }
      assert(!p.suspended && gGpuFreezes == 2 && gGpuResumes == 2); ++cases; }
    std::printf("%u resume-gate scenarios passed (production setPowerState/adoptQueue, fake hardware).\n", cases);
    return 0;
}
'''

with tempfile.TemporaryDirectory(prefix='phx-resume-') as folder:
    source = Path(folder) / 'resume.cpp'
    binary = Path(folder) / 'resume'
    prelude = PRELUDE.replace('STATE_BLOCK', state_block).replace('QUEUE_TYPE', queue_type).replace('PUBLISH', publish)
    body = method('IOReturn PhxBringup::setPowerState(') + '\n' + method('IOReturn PhxBringup::adoptQueue(')
    source.write_text(prelude + body + TESTS)
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                    '-Wno-unused-function', '-Wno-unused-variable', '-fsanitize=address,undefined', str(source), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
