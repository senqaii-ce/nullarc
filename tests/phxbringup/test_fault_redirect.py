#!/usr/bin/env python3
"""orch-109: the production vmFaultSetup / faultRegsHold / vmFaultVerify bodies against fake registers and pages.

A GPUVM fault is redirected to the default page in L2 PROTECTION_FAULT_DEFAULT_ADDR (and the contexts' *_ENABLE_DEFAULT
bits send faults there in either mode). The setup must point it at a full, aligned, wired page of ours and accept a
mode only as read back; otherwise no GPU work is accepted. Covers: redirect and stop modes, page allocation, prepare
and segment failures, address and CNTL readback mismatches, registers lost later (re-applied, or work stays refused),
the CNTL status-clear strobe, sleep/suspend, and the lock discipline. No kext, no GPU.
"""
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / 'src/phxbringup/PhxBringup.cpp').read_text()


def method(signature):
    start = SOURCE.index(signature)
    end = SOURCE.index('{', start) + 1
    depth = 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]


def line_with(text):
    i = SOURCE.index(text)
    return SOURCE[SOURCE.rindex('\n', 0, i) + 1:SOURCE.index(';', i) + 1]


def block(start, end):
    i = SOURCE.index(start)
    return SOURCE[i:SOURCE.index(end, i)]


PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>
using SInt32 = int; using IOReturn = int; using IOByteCount = uint64_t; using addr64_t = uint64_t;
static const IOReturn kIOReturnSuccess = 0, kIOReturnNoMemory = 0x2bd;
enum { kIODirectionInOut = 3, kIOMemoryPhysicallyContiguous = 0x10, kIOMemoryMapperNone = 0x800 };
static void *kernel_task = nullptr;
static int OSIncrementAtomic(volatile SInt32 *p) { return (*p)++; }
#define SYSCTL_INT(...)
#define IOLog(...) ((void)0)
static int gVmFaultRedirect = 1;
static const uint16_t kFltEvHang = 10;
struct Ev { uint16_t type; uint32_t a; uint64_t b, c; };
static std::vector<Ev> events;
static void fltEvent(uint16_t t, uint32_t a, uint64_t b, uint64_t c) { events.push_back({t, a, b, c}); }
struct IOLock { int depth = 0; };
static int lockDepth;
static void IOLockLock(IOLock *l) { assert(l->depth == 0); l->depth++; lockDepth++; }
static void IOLockUnlock(IOLock *l) { assert(l->depth == 1); l->depth--; lockDepth--; }
// a fake wired page: what creation, prepare and the physical segment give back
static struct { bool create = true; IOReturn prepare = 0; uint64_t pa = 0x12345000; uint64_t seg = 4096; int prepares = 0,
                completes = 0, releases = 0, creates = 0; } pg;
struct IOBufferMemoryDescriptor {
    alignas(4096) uint8_t bytes[4096];
    static IOBufferMemoryDescriptor *inTaskWithPhysicalMask(void *, unsigned, uint64_t len, uint64_t mask) {
        assert(len == 4096 && mask == 0x000000FFFFFFF000ull);
        if (!pg.create) return nullptr;
        pg.creates++; auto *b = new IOBufferMemoryDescriptor; memset(b->bytes, 0xAB, 4096); return b; }
    IOReturn prepare() { pg.prepares++; return pg.prepare; }
    void complete() { pg.completes++; }
    void release() { pg.releases++; delete this; }
    addr64_t getPhysicalSegment(uint64_t off, IOByteCount *len, unsigned opt) {
        assert(off == 0 && opt == kIOMemoryMapperNone); if (len) *len = pg.seg; return pg.pa; }
    void *getBytesNoCopy() { return bytes; }
};
static inline void bzero_(void *p, size_t n) { memset(p, 0, n); }
#define bzero bzero_
'''

CLASS = r'''
// fake registers: writes land unless dropped, reads may be masked
static uint32_t regs[0x3000];
static uint32_t dropWrites = 0, readMask[0x3000];
static int guardDepth, wregs, rregs;
class PhxBringup {
public:
    enum : uint32_t { kFaultUnverified = 0, kFaultRedirect = 1, kFaultStop = 2 };
    bool faultModeVerified() const { return faultMode != kFaultUnverified; }
    bool faultRegsHold() const;
    void faultLostLocked();
    void vmFaultVerify();
    void vmFaultSetup();
    bool mmio = true, suspended = false, isSleeping = false, ready = true, safe = true;
    IOLock lockObject; IOLock *gpuLock = &lockObject;
    bool gpuReady() const { return ready; }
    bool gpuReadyLocked() const { assert(lockObject.depth == 1); return ready; }
    bool dmaSafe() const { return safe; }
    struct GfxGuard { const PhxBringup *p; explicit GfxGuard(const PhxBringup *q) : p(q) { guardDepth++; } ~GfxGuard() { guardDepth--; } };
    IOBufferMemoryDescriptor *faultPage{nullptr};
    uint64_t faultPagePhys{0};
    uint32_t faultMode{kFaultUnverified};
    uint32_t faultDefLo{0}, faultDefHi{0}, faultCntl{0};
    uint32_t rreg(uint32_t r) const { assert(guardDepth > 0); rregs++; return regs[r] & ~readMask[r]; }
    void wreg(uint32_t r, uint32_t v) const { assert(guardDepth > 0); wregs++; if (r != dropWrites) regs[r] = v; }
};
'''

TESTS = r'''
static int cases;
static void reset() {
    memset(regs, 0, sizeof regs); memset(readMask, 0, sizeof readMask); dropWrites = 0; wregs = 0;
    pg = {}; events.clear(); gVmFaultRedirect = 1;
    gVmFaultMode = gVmFaultSetupFails = gVmFaultRegsLost = gVmFaultRefused = 0;
    regs[kRegFaultDefLo] = 0xa23c; regs[kRegFaultCntl] = 0x2;   // the bring-up's values (Linux's page)
}
static void setup(PhxBringup &p) { IOLockLock(p.gpuLock); p.vmFaultSetup(); IOLockUnlock(p.gpuLock); }
int main() {
    { reset(); PhxBringup p; setup(p);   // redirect to our page, as read back
      assert(p.faultMode == PhxBringup::kFaultRedirect && gVmFaultMode == 1 && p.faultModeVerified());
      assert(regs[kRegFaultDefLo] == 0x12345 && regs[kRegFaultDefHi] == 0 && regs[kRegFaultCntl] == kFaultCntlRedirect);
      assert(pg.prepares == 1 && pg.completes == 0 && pg.releases == 0 && p.faultPagePhys == 0x12345000);
      for (int i = 0; i < 4096; i++) assert(p.faultPage->bytes[i] == 0);
      assert(guardDepth == 0 && lockDepth == 0 && p.faultRegsHold());
      setup(p); assert(pg.creates == 1 && p.faultMode == PhxBringup::kFaultRedirect); ++cases; }
    { reset(); gVmFaultRedirect = 0; PhxBringup p; setup(p);   // stop on fault: the default page is still ours
      assert(p.faultMode == PhxBringup::kFaultStop && gVmFaultMode == 2);
      assert(regs[kRegFaultDefLo] == 0x12345 && regs[kRegFaultCntl] == kFaultCntlStop); ++cases; }
    { reset(); pg.create = false; PhxBringup p; setup(p);   // no page: nothing written, no work
      assert(!p.faultModeVerified() && gVmFaultSetupFails == 1 && wregs == 0 && regs[kRegFaultDefLo] == 0xa23c && !p.faultPage);
      ++cases; }
    { reset(); pg.prepare = kIOReturnNoMemory; PhxBringup p; setup(p);   // prepare fails: released, never completed
      assert(!p.faultModeVerified() && pg.releases == 1 && pg.completes == 0 && wregs == 0 && !p.faultPage); ++cases; }
    const uint64_t badPa[] = { 0, 0x12345800, 1ull << 40, 0x12345000 };
    const uint64_t badSeg[] = { 4096, 4096, 4096, 2048 };
    for (int k = 0; k < 4; k++) {   // no segment, unaligned, out of the mask, short: completed, released, not used
      reset(); pg.pa = badPa[k]; pg.seg = badSeg[k]; PhxBringup p; setup(p);
      assert(!p.faultModeVerified() && pg.completes == 1 && pg.releases == 1 && wregs == 0 && !p.faultPage && !p.faultPagePhys);
      ++cases; }
    { reset(); dropWrites = kRegFaultDefLo; PhxBringup p; setup(p);   // the address does not stick: stop, unverified
      assert(!p.faultModeVerified() && gVmFaultSetupFails == 1 && regs[kRegFaultCntl] == kFaultCntlStop); ++cases; }
    { reset(); readMask[kRegFaultDefHi] = 0; regs[kRegFaultDefHi] = 0; dropWrites = kRegFaultDefHi; pg.pa = 0x12345000;
      PhxBringup p; setup(p); assert(p.faultModeVerified()); ++cases; }   // hi stays 0 = the value wanted: verified
    { reset(); readMask[kRegFaultCntl] = 0x4; PhxBringup p; setup(p);   // CNTL does not read back what was written
      assert(!p.faultModeVerified() && gVmFaultSetupFails == 1 && gVmFaultMode == 0); ++cases; }
    { reset(); PhxBringup p; setup(p); regs[kRegFaultCntl] |= 1;   // the status-clear strobe is not a change
      assert(p.faultRegsHold()); p.vmFaultVerify(); assert(gVmFaultRegsLost == 0 && events.empty()); ++cases; }
    { reset(); PhxBringup p; setup(p);   // registers lost (a reset the driver did not see): applied again
      memset(regs, 0, sizeof regs); assert(!p.faultRegsHold());
      p.vmFaultVerify();
      assert(p.faultModeVerified() && gVmFaultRegsLost == 1 && regs[kRegFaultDefLo] == 0x12345 && regs[kRegFaultCntl] == kFaultCntlRedirect);
      assert(events.size() == 1 && events[0].type == kFltEvHang + 11 && events[0].a == 0x12345 && events[0].c == kFaultCntlRedirect);
      assert(lockDepth == 0 && guardDepth == 0); ++cases; }
    { reset(); PhxBringup p; setup(p);   // lost and cannot be applied again: work stays refused
      memset(regs, 0, sizeof regs); readMask[kRegFaultCntl] = 0xffffffff;
      p.vmFaultVerify(); assert(!p.faultModeVerified() && gVmFaultRegsLost == 1 && gVmFaultMode == 0);
      p.vmFaultVerify(); assert(!p.faultModeVerified() && gVmFaultRegsLost == 1 && gVmFaultSetupFails == 2);
      readMask[kRegFaultCntl] = 0; p.vmFaultVerify(); assert(p.faultModeVerified()); ++cases; }   // a later tick recovers
    { reset(); pg.create = false; PhxBringup p; setup(p); assert(!p.faultModeVerified());   // unverified at adoption
      pg.create = true; p.vmFaultVerify(); assert(p.faultModeVerified() && gVmFaultRegsLost == 0); ++cases; }   // the tick retries
    { reset(); PhxBringup p; setup(p); memset(regs, 0, sizeof regs);   // asleep / suspended / GPU not ready / DMA unsafe: untouched
      for (int k = 0; k < 4; k++) {
        p.isSleeping = k == 0; p.suspended = k == 1; p.ready = k != 2; p.safe = k != 3; const int w = wregs, r = rregs;
        p.vmFaultVerify(); assert(wregs == w && rregs == r && gVmFaultRegsLost == 0 && lockDepth == 0); }   // no MMIO at all
      ++cases; }
    { reset(); PhxBringup p; p.mmio = false; setup(p); assert(!p.faultModeVerified() && wregs == 0 && pg.creates == 0); ++cases; }
    printf("PASS: %d fault-redirect scenarios (production vmFaultSetup/faultRegsHold/vmFaultVerify, fake hardware)\n", cases);
    return 0;
}
'''


def main():
    consts = line_with('kRegFaultCntl = 0x2824')
    globals_ = block('static constexpr uint32_t kFaultCntlRedirect', 'void PhxBringup::vmFaultSetup()')
    bodies = [method('void PhxBringup::vmFaultSetup()'), method('bool PhxBringup::faultRegsHold() const'),
              method('void PhxBringup::faultLostLocked()'), method('void PhxBringup::vmFaultVerify()')]
    src = PRELUDE + consts + '\n' + globals_ + CLASS + '\n'.join(bodies) + TESTS
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'fault.cpp', Path(d) / 'fault'
        c.write_text(src)
        subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter',
                        '-Wno-unused-variable', '-Wno-unused-const-variable', '-fsanitize=address,undefined',
                        str(c), '-o', str(exe)], check=True)
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr, end='')
        return r.returncode


if __name__ == '__main__':
    raise SystemExit(main())
