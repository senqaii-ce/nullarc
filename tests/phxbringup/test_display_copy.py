#!/usr/bin/env python3
"""orch-120 (B-47): the GPU display copy, offline.

1. phx_display_copy.h: the scan-out region check and the exact DMA_DATA words (one block when pitches match, split at
   the 26-bit byte count; one packet per row otherwise; CP_SYNC only on the last; capacity refused).
2. The production PhxBringup bodies (dcRun, dcSelfTest, displayCopySetup, displayCopy, callPlatformFunction) against a
   fake GPU that executes the submitted DMA_DATA packets through the context's own mappings: the self-test passes on a
   correct GPU and fails on one that drops bytes; a frame lands on the fake scan-out pixel for pixel (equal and different
   pitches); the frame's pages are unmapped only after the fence; a fence that never comes stops DMA and keeps the frame
   (retained, prepared, still mapped); invalid regions, sizes and requests are refused. No kext, no GPU.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'src/phxbringup'
SOURCE = (SRC / 'PhxBringup.cpp').read_text()


def method(signature):
    start = SOURCE.index(signature)
    end = SOURCE.index('{', start) + 1
    depth = 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    return SOURCE[start:end]


def block(start, end):
    i = SOURCE.index(start)
    return SOURCE[i:SOURCE.index(end, i)]


PRELUDE = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <vector>
#include <functional>
enum { kIOMemoryMapperNone = 0x800 };
using SInt32 = int; using SInt64 = long long; using IOReturn = int; using IOByteCount = uint64_t; using addr64_t = uint64_t;
static const IOReturn kIOReturnSuccess = 0, kIOReturnBadArgument = 0x2c2, kIOReturnNotReady = 0x2d8, kIOReturnNoMemory = 0x2bd,
    kIOReturnNoResources = 0x2be, kIOReturnTimeout = 0x2d6, kIOReturnNotPermitted = 0x2e2, kIOReturnIOError = 0x2ca;
enum { kIODirectionInOut = 3 };
static void *kernel_task = nullptr;
static const uint64_t PAGE_SIZE = 4096;
#define PHX_AMDGPU_VM_PAGE_WRITEABLE  (1u << 2)
#define PHX_AMDGPU_VM_MTYPE_UC        (4u << 5)
#define SYSCTL_QUAD(...)
#define SYSCTL_INT(...)
#define SYSCTL_PROC(...)
struct sysctl_req { void *newptr; };
#define SYSCTL_HANDLER_ARGS (void *oidp, void *arg1, int arg2, struct sysctl_req *req)
static int sysctl_handle_int(void *, int *, int, struct sysctl_req *) { return 0; }
#define EINVAL 22
#define EIO 5
#define IOLog(...) ((void)0)
static long long OSIncrementAtomic64(volatile SInt64 *p) { return (*p)++; }
static bool OSCompareAndSwapPtr(void *o, void *n, void *volatile *p) { if (*p != o) return false; *p = n; return true; }
struct IOLock { int depth = 0; };
static IOLock *IOLockAlloc() { return new IOLock; }
static void IOLockFree(IOLock *l) { delete l; }
static void IOLockLock(IOLock *l) { assert(l->depth == 0); l->depth++; }
static void IOLockUnlock(IOLock *l) { assert(l->depth == 1); l->depth--; }
static uint64_t clockNs;
static void IODelay(unsigned us) { clockNs += us * 1000ull; }
static uint64_t fltNs() { return clockNs; }
static inline void bzero_(void *p, size_t n) { memset(p, 0, n); }
#define bzero bzero_
// fake memory: buffers own bytes; a "physical" descriptor points into the fake carve-out
static std::vector<uint8_t> carve(64u << 20);
static const uint64_t kCarvePhys = 0x340000000ull;
struct IOMemoryDescriptor {
    uint8_t *bytes = nullptr; uint64_t len = 0; bool owned = false;
    int retains = 0, releases = 0, prepares = 0, completes = 0;
    virtual ~IOMemoryDescriptor() { if (owned) delete[] bytes; }
    uint64_t getLength() const { return len; }
    void retain() { retains++; }
    void release() { releases++; }
    IOReturn prepare() { prepares++; return 0; }
    void complete() { completes++; }
    void *getBytesNoCopy() { return bytes; }
    // fake physical pages: page-aligned, one page per segment; badPage turns one page misaligned (1), short (2) or absent (3)
    int64_t badPage = -1; int badKind = 0;
    addr64_t getPhysicalSegment(uint64_t off, IOByteCount *segLen, int) {
        if (off >= len) { *segLen = 0; return 0; }
        const uint64_t pa = 0x80000000ull + off; *segLen = len - off < 4096 ? len - off : 4096;
        if ((int64_t)(off / 4096) == badPage) {
            if (badKind == 1) return pa + 0x40;
            if (badKind == 2) { *segLen = 2048; return pa; }
            return 0; }
        return pa; }
    static IOMemoryDescriptor *withPhysicalAddress(uint64_t phys, uint64_t n, int) {
        assert(phys >= kCarvePhys && phys - kCarvePhys + n <= carve.size());
        auto *m = new IOMemoryDescriptor; m->bytes = carve.data() + (phys - kCarvePhys); m->len = n; return m; }
};
static int buffersMade, failBuffers;
struct IOBufferMemoryDescriptor;
static std::vector<IOBufferMemoryDescriptor *> made;
struct IOBufferMemoryDescriptor : IOMemoryDescriptor {
    static IOBufferMemoryDescriptor *inTaskWithOptions(void *, int, uint64_t n, uint64_t) {
        if (failBuffers) return nullptr;
        auto *b = new IOBufferMemoryDescriptor; b->bytes = new uint8_t[n](); b->len = n; b->owned = true; buffersMade++;
        made.push_back(b); return b; }
};
struct OSSymbol { const char *s; bool isEqualTo(const char *o) const { return !strcmp(s, o); } };
'''

CLASS = r'''
struct Mapping { IOMemoryDescriptor *md; uint64_t off, size; uint32_t flags; };
struct Ev { char what; uint64_t va; };
static std::vector<Ev> evlog;
class PhxBringup {
public:
    // the fake GPU and the driver state the display copy uses
    std::map<uint64_t, Mapping> maps;            // context VA -> mapping
    uint64_t gSeq = 0, retired = 0, aperPhys = 0x440000000ull;
    int retireAfterPolls = 0, polls = 0, dropBytes = 0, extraBytes = 0, submitFail = 0, failed = 0, ctxs = 0, unmapFailAt = -1, unmaps = 0;
    bool scanoutPublished = true;
    bool safe = true, never = false, ready = true, fmode = true, unsafeAfterSubmit = false;
    bool lastMemSync = false, lastGfx = false;
    uint64_t fbAperPhys = 0x440000000ull, fbAperLen = 256ull << 20, fbSize = 4ull << 30, fbPhys = kCarvePhys;
    bool gpuReady() const { return ready; }
    bool dmaSafe() const { return safe; }
    bool faultModeVerified() const { return fmode; }
    void failDma(uint32_t, const char *) { failed++; safe = false; }
    uint32_t vmidAlloc() { return ++ctxs; }
    int mapFailAt = -1, mapsDone = 0;
    IOReturn vmMap(uint32_t h, uint64_t va, IOMemoryDescriptor *md, uint64_t off, uint64_t size, uint32_t flags) {
        assert(h == dcCtx && !maps.count(va) && off + size <= md->getLength() && size % 4096 == 0);
        maps[va] = Mapping{md, off, size, flags}; evlog.push_back({'M', va});
        return mapsDone++ == mapFailAt ? kIOReturnTimeout : 0; }   // Timeout: entries written, no TLB acknowledgement
    IOReturn vmUnmap(uint32_t h, uint64_t va, uint64_t size) {
        assert(h == dcCtx && maps.count(va) && maps[va].size == size);
        if (unmaps++ == unmapFailAt) { evlog.push_back({'X', va}); return kIOReturnTimeout; }   // no TLB acknowledgement
        maps.erase(va); evlog.push_back({'U', va}); return 0; }
    uint8_t *at(uint64_t va, uint64_t n, bool write) {
        for (auto &kv : maps) {
            const Mapping &m = kv.second;
            if (va >= kv.first && va + n <= kv.first + m.size) {
                if (write) assert((m.flags & PHX_AMDGPU_VM_PAGE_WRITEABLE) && "the GPU wrote through a read-only mapping");
                return m.md->bytes + m.off + (va - kv.first);
            }
        }
        assert(!"the GPU touched an unmapped address"); return nullptr;
    }
    uint8_t *atSoft(uint64_t va, uint64_t n) {
        for (auto &kv : maps)
            if (va >= kv.first && va + n <= kv.first + kv.second.size) return kv.second.md->bytes + kv.second.off + (va - kv.first);
        return nullptr; }
    IOReturn gpuSubmit(uint32_t h, bool gfx, const uint64_t *va, const uint32_t *dw, uint32_t n, uint64_t *seq, bool memSync) {
        assert(h == dcCtx && n == 1 && *va == phxdc::kIbVa);
        if (submitFail) return kIOReturnNotReady;
        lastMemSync = memSync; lastGfx = gfx;
        assert(maps.count(phxdc::kIbVa) && maps[phxdc::kIbVa].flags == PHX_AMDGPU_VM_MTYPE_UC);
        const uint32_t *ib = (const uint32_t *)at(*va, *dw * 4ull, false);
        for (uint32_t i = 0; i < *dw; i += 7) {
            assert(ib[i] == phxdc::kDmaDataHeader && (ib[i + 1] & ~phxdc::kDmaDataCpSync) == phxdc::kDmaDataControl);
            assert(((ib[i + 1] & phxdc::kDmaDataCpSync) != 0) == (i + 7 == *dw));
            const uint64_t s = ib[i + 2] | (uint64_t)ib[i + 3] << 32, d = ib[i + 4] | (uint64_t)ib[i + 5] << 32;
            const uint32_t c = ib[i + 6], k = c > (uint32_t)dropBytes ? c - dropBytes : 0;
            uint8_t *dp = nullptr, *sp = nullptr;   // extraBytes: a GPU that overruns, where that stays inside the mappings
            if (extraBytes && (dp = atSoft(d, c + extraBytes)) && (sp = atSoft(s, c + extraBytes))) memcpy(dp, sp, k + extraBytes);
            else memcpy(at(d, c, true), at(s, c, false), k);
        }
        *seq = ++gSeq; evlog.push_back({'S', *seq});
        if (unsafeAfterSubmit) safe = false;
        return 0;
    }
    IOLock *gpuLock = IOLockAlloc();
    uint64_t gpuRetiredLocked() { assert(gpuLock->depth == 1); return retired; }
    bool gpuReadyLocked() const { assert(gpuLock->depth == 1); return ready; }
    bool suspended = false, isSleeping = false;
    uint64_t gpuRetired() {
        if (!never && ++polls > retireAfterPolls) retired = gSeq;
        return retired; }
    // the production state and bodies
    uint32_t dcCtx{0};
    IOBufferMemoryDescriptor *dcIb{nullptr};
    IOMemoryDescriptor *dcDst{nullptr};
    IOLock *dcLock{nullptr};
    uint64_t dcOff{0}, dcBytes{0};
    uint32_t dcW{0}, dcH{0}, dcPitch{0};
    IOReturn displayCopySetup(uint64_t scanoutPhys, uint32_t width, uint32_t height, uint32_t pitch);
    bool dcEnsureContext();
    IOReturn dcRunSelfTest();
    uint64_t pubPhys = 0x440000000ull; uint32_t pubW = 1920, pubH = 1200, pubPitch = 7680;
    bool dcScanoutMatches(uint64_t phys, uint32_t w, uint32_t h, uint32_t pitch) {
        return scanoutPublished && phys == pubPhys && w == pubW && h == pubH && pitch == pubPitch; }
    IOReturn displayCopy(IOMemoryDescriptor *src, uint64_t srcBytes, uint32_t srcPitch, uint32_t width, uint32_t height);
    IOReturn dcRun(uint64_t srcVa, uint32_t srcPitch, uint64_t dstVa, uint32_t dstPitch, uint32_t rowBytes, uint32_t height);
    bool dcSelfTest();
    IOReturn callPlatformFunction(const OSSymbol *fn, bool wait, void *p1, void *p2, void *p3, void *p4);
    struct Base { IOReturn callPlatformFunction(const OSSymbol *, bool, void *, void *, void *, void *) { return 0x2c7; } };
};
namespace IOService { static IOReturn callPlatformFunction(const OSSymbol *, bool, void *, void *, void *, void *) { return 0x2c7; } }
'''

TESTS = r'''
static int cases;
static uint32_t pix(uint32_t x, uint32_t y) { return 0xFF000000u | (x * 2654435761u ^ y * 40503u); }
static IOMemoryDescriptor *frame(uint32_t w, uint32_t h, uint32_t pitch) {
    auto *b = IOBufferMemoryDescriptor::inTaskWithOptions(nullptr, 0, ((uint64_t)pitch * h + 4095) & ~4095ull, 4096);
    for (uint32_t y = 0; y < h; y++) for (uint32_t x = 0; x < w; x++) ((uint32_t *)(b->bytes + (uint64_t)y * pitch))[x] = pix(x, y);
    return b;
}
static bool scanoutHas(uint64_t off, uint32_t w, uint32_t h, uint32_t pitch) {
    for (uint32_t y = 0; y < h; y++) for (uint32_t x = 0; x < w; x++)
        if (((uint32_t *)(carve.data() + off + (uint64_t)y * pitch))[x] != pix(x, y)) return false;
    return true;
}
static void reset() { gDcState = 0; gDcSelfTest = 0; gDcCopies = gDcFailures = gDcWaitUsMax = 0; evlog.clear(); clockNs = 0; failBuffers = 0;
                      std::fill(carve.begin(), carve.end(), 0); }
int main() {
    {   // the header: region and packets
        uint64_t b = 0;
        assert(phxdc::regionOk(0, 1920, 1200, 7680, 256ull << 20, 0x0F000000, 0x100000, &b) && b == 9216000);
        assert(phxdc::regionOk(0, 1920, 1199, 7680, 256ull << 20, 0, 0, &b) && b == 9211904);              // rounded up
        assert(!phxdc::regionOk((256ull << 20) - 9211904 + 4096, 1920, 1199, 7680, 256ull << 20, 0, 0, &b)); // only the rounded tail past
        assert(phxdc::regionOk((256ull << 20) - 9211904, 1920, 1199, 7680, 256ull << 20, 0, 0, &b));
        assert(!phxdc::regionOk(0x0F000000 - 9211904 + 4096, 1920, 1199, 7680, 256ull << 20, 0x0F000000, 0x100000, &b));   // rounded tail on the record
        assert(!phxdc::regionOk(0x0EF00000, 1920, 1200, 7680, 256ull << 20, 0x0F000000, 0x100000, &b));   // flight record
        assert(!phxdc::regionOk(0x100, 1920, 1200, 7680, 256ull << 20, 0, 0, &b));                         // unaligned
        assert(!phxdc::regionOk((256ull << 20) - 4096, 1920, 1200, 7680, 256ull << 20, 0, 0, &b));          // past the end
        assert(!phxdc::regionOk(0, 1920, 1200, 7676, 256ull << 20, 0, 0, &b) && !phxdc::regionOk(0, 0, 1, 4, 1 << 20, 0, 0, &b));
        uint32_t ib[64];
        assert(phxdc::buildIb(ib, 64, 0x1000, 7680, 0x9000, 7680, 7680, 1200) == 7);
        assert(ib[0] == 0xC0055000u && ib[1] == 0xE0300000u && ib[2] == 0x1000 && ib[4] == 0x9000 && ib[6] == 9216000);
        assert(phxdc::buildIb(ib, 64, 0, 8192, 0, 8192, 8192, 16384) == 21);   // 128 MiB in three packets
        assert(ib[6] == phxdc::kMaxPacketBytes && ib[13] == phxdc::kMaxPacketBytes && ib[20] == 8192u * 16384 - 2 * phxdc::kMaxPacketBytes);
        assert(ib[1] == 0x60300000u && ib[8] == 0x60300000u && ib[15] == 0xE0300000u);
        assert(ib[16] == (uint32_t)(2ull * phxdc::kMaxPacketBytes) && ib[17] == 0);
        assert(phxdc::buildIb(ib, 64, 0x100000000ull, 8192, 0x200000000ull, 7680, 7680, 3) == 21);   // rows
        assert(ib[3] == 1 && ib[5] == 2 && ib[9] == 8192 && ib[11] == 7680 && ib[1] == 0x60300000u && ib[15] == 0xE0300000u);
        assert(phxdc::buildIb(ib, 20, 0, 8192, 0, 7680, 7680, 3) == 0 && phxdc::buildIb(ib, 64, 0, 4, 0, 8, 8, 1) == 0);
        ++cases; }
    {   // the self-test runs alone (no scan-out mapped): pass, its buffers unmapped and released, once per boot
        reset(); PhxBringup p;
        assert(p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == kIOReturnNotReady);   // no lock, no self-test yet
        p.ready = false; assert(p.dcRunSelfTest() == kIOReturnNotReady && gDcSelfTest == 0); p.ready = true;
        assert(p.dcRunSelfTest() == 0 && gDcSelfTest == 1 && p.gSeq == 2 && p.lastMemSync && p.lastGfx);
        assert(p.maps.size() == 1 && p.maps.count(phxdc::kIbVa) && p.maps[phxdc::kIbVa].flags == PHX_AMDGPU_VM_MTYPE_UC);
        assert(!p.maps.count(phxdc::kDstVa) && p.dcRunSelfTest() == 0 && p.gSeq == 2 && gDcState == 0); ++cases; }
    for (int fault = 0; fault < 4; fault++) {   // drops bytes / overruns into the padding / an unmapping unacknowledged / a hang
        reset(); PhxBringup p;
        if (fault == 0) p.dropBytes = 4;
        if (fault == 1) p.extraBytes = 4;
        if (fault == 2) p.unmapFailAt = 0;
        if (fault == 3) p.never = true;
        const IOReturn st = p.dcRunSelfTest();
        if (st == 0 || gDcSelfTest != 2) { printf("fault %d: self-test %#x state %d\n", fault, st, (int)gDcSelfTest); return 1; }
        assert(p.dcRunSelfTest() == (fault == 3 ? kIOReturnNotReady : kIOReturnNotPermitted));   // a hang also stopped DMA
        assert(p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == (fault == 3 ? kIOReturnNotReady : kIOReturnNotPermitted));
        assert(!p.maps.count(phxdc::kDstVa));
        if (fault >= 2) assert(p.maps.count(phxdc::kTestVa) && "buffers whose unmapping or copy was not confirmed stay mapped");
        ++cases; }
    for (int at = 0; at < 3; at++) {   // orch-122: a mapping without a TLB acknowledgement (IB, A, B): what it maps stays
        reset(); PhxBringup p; made.clear(); p.mapFailAt = at;
        assert(p.dcRunSelfTest() != 0 && gDcSelfTest == 2);
        assert(!made.empty() && made[0]->releases == 0);                       // the IB or buffer A, mapped live: kept
        if (at >= 1) assert(made.size() == 3 && made[1]->releases == 0 && made[2]->releases == 0 && p.maps.count(phxdc::kTestVa));
        if (at == 2) assert(p.maps.count(phxdc::kTestVa + (64u << 10)));
        ++cases; }
    for (int kind = 1; kind <= 3; kind++) {   // orch-123: a misaligned, short or absent source page: nothing mapped or submitted
        reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680); f->badPage = 1000; f->badKind = kind;
        const uint64_t seq = p.gSeq; evlog.clear();
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnBadArgument && p.gSeq == seq && evlog.empty());
        assert(!p.maps.count(phxdc::kSrcVa) && f->prepares == 1 && f->completes == 1 && f->releases == 1 && gDcCopies == 0);
        f->badPage = -1; assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == 0 && gDcCopies == 1); ++cases; }
    {   // the frame's mapping without a TLB acknowledgement: nothing submitted, but the frame stays held, uncertain
        reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680); p.mapFailAt = p.mapsDone; const uint64_t seq = p.gSeq;
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnTimeout && p.gSeq == seq && gDcCopies == 0);
        assert(p.maps.count(phxdc::kSrcVa) && f->retains == 1 && f->prepares == 1 && f->completes == 0 && f->releases == 0); ++cases; }
    {   // the panel destination: exactly PhxAMDFB's published surface, page-rounded range in VRAM, clear of the flight record
        const uint64_t bad[4] = {0x43FFFF000ull, 0x440000000ull + 0x0EF00000, 0x440000100ull, 0x440000000ull + (256ull << 20) - 8192};
        for (uint64_t x : bad) {
            reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0); p.pubPhys = x;
            assert(p.displayCopySetup(x, 1920, 1200, 7680) == kIOReturnBadArgument && gDcState == 2);
            assert(p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == kIOReturnNotPermitted && !p.maps.count(phxdc::kDstVa)); }
        reset(); { PhxBringup p; assert(p.dcRunSelfTest() == 0);   // not what PhxAMDFB validated
            assert(p.displayCopySetup(0x440200000ull, 1920, 1200, 7680) == kIOReturnBadArgument && gDcState == 2); }
        reset(); { PhxBringup p; assert(p.dcRunSelfTest() == 0); p.scanoutPublished = false;
            assert(p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == kIOReturnBadArgument); }
        reset(); { PhxBringup p; assert(p.dcRunSelfTest() == 0); p.pubW = 1919;   // geometry differs
            assert(p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == kIOReturnBadArgument); }
        reset(); { PhxBringup p; assert(p.dcRunSelfTest() == 0); p.pubH = 1199;
            // 1920x1199 at 7680: 9,208,320 B, page-rounded 9,211,904: the rounded range is what is mapped
            assert(p.displayCopySetup(0x440000000ull, 1920, 1199, 7680) == 0 && p.maps[phxdc::kDstVa].size == 9211904); }
        ++cases; }
    for (int pitchCase = 0; pitchCase < 2; pitchCase++) {   // a frame lands pixel for pixel; held before, given back after the fence
        reset(); PhxBringup p; const uint64_t off = 0x200000;
        p.pubPhys = 0x440000000ull + off; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull + off, 1920, 1200, 7680) == 0);
        const uint32_t sp = pitchCase ? 8192 : 7680; IOMemoryDescriptor *f = frame(1920, 1200, sp);
        evlog.clear(); p.retireAfterPolls = 5; p.polls = 0;
        assert(p.displayCopy(f, (uint64_t)sp * 1200, sp, 1920, 1200) == 0 && gDcCopies == 1);
        assert(scanoutHas(off, 1920, 1200, 7680) && !p.maps.count(phxdc::kSrcVa));
        assert(evlog.size() == 3 && evlog[0].what == 'M' && evlog[1].what == 'S' && evlog[2].what == 'U');
        assert(f->retains == 1 && f->prepares == 1 && f->completes == 1 && f->releases == 1 && p.polls > 5); ++cases; }
    {   // the unmapping not acknowledged: the frame stays held and mapped, not counted as copied, reported uncertain
        reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680); p.unmapFailAt = p.unmaps;
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnTimeout && gDcCopies == 0 && gDcFailures == 1);
        assert(p.maps.count(phxdc::kSrcVa) && f->retains == 1 && f->prepares == 1 && f->completes == 0 && f->releases == 0); ++cases; }
    {   // a fence that never comes: DMA stops, the frame stays mapped and held
        reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680); p.never = true;
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnTimeout && p.failed == 1 && !p.safe);
        assert(p.maps.count(phxdc::kSrcVa) && f->retains == 1 && f->prepares == 1 && f->completes == 0 && f->releases == 0); ++cases; }
    {   // DMA turns unsafe while waiting (another stop): the same, without a second stop
        reset(); PhxBringup p; assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680); p.never = true; p.unsafeAfterSubmit = true;
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnTimeout && p.failed == 0);
        assert(p.maps.count(phxdc::kSrcVa) && f->completes == 0 && f->releases == 0); ++cases; }
    {   // refusals: before setup, sizes, short source; a submit refused: unmapped at once and given back
        reset(); PhxBringup p; IOMemoryDescriptor *f = frame(1920, 1200, 7680);
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnNotReady);
        assert(p.dcRunSelfTest() == 0 && p.displayCopySetup(0x440000000ull, 1920, 1200, 7680) == 0);
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1080) == kIOReturnBadArgument);
        assert(p.displayCopy(f, 7680ull * 1199, 7680, 1920, 1200) == kIOReturnBadArgument);
        assert(p.displayCopy(f, 7680ull * 1200, 7676, 1920, 1200) == kIOReturnBadArgument && gDcFailures == 3);
        p.submitFail = 1; evlog.clear();
        assert(p.displayCopy(f, 7680ull * 1200, 7680, 1920, 1200) == kIOReturnNotReady && !p.maps.count(phxdc::kSrcVa));
        assert(evlog.size() == 2 && evlog[0].what == 'M' && evlog[1].what == 'U');
        assert(f->retains == 1 && f->completes == 1 && f->releases == 1); ++cases; }
    {   // orch-124: the GPU's progress for PhxAccel: issued and retired under gpuLock; not ready when DMA is stopped
        reset(); PhxBringup p; OSSymbol seq{PHX_DC_FN_SEQ};
        p.gSeq = 77; p.retired = 70;
        PhxDisplayCopyRequest q{}; q.version = PHX_DC_ABI_VERSION;
        assert(p.callPlatformFunction(&seq, false, &q, nullptr, nullptr, nullptr) == 0 && q.status == 0);
        assert(q.scanoutPhys == 77 && q.srcBytes == 70 && p.gpuLock->depth == 0);
        p.safe = false; q.status = 0;
        assert(p.callPlatformFunction(&seq, false, &q, nullptr, nullptr, nullptr) == 0 && q.status == (unsigned)kIOReturnNotReady);
        p.safe = true;
        for (int k = 0; k < 3; k++) {   // orch-125: not ready, suspended or sleeping, read under the lock
            p.ready = k != 0; p.suspended = k == 1; p.isSleeping = k == 2; q.status = 0;
            assert(p.callPlatformFunction(&seq, false, &q, nullptr, nullptr, nullptr) == 0 && q.status == (unsigned)kIOReturnNotReady);
            assert(p.gpuLock->depth == 0); }
        q.version = 9; assert(p.callPlatformFunction(&seq, false, &q, nullptr, nullptr, nullptr) == kIOReturnBadArgument); ++cases; }
    {   // the platform-function entry
        reset(); PhxBringup p; OSSymbol setup{PHX_DC_FN_SETUP}, copy{PHX_DC_FN_COPY}, other{"somethingElse"};
        assert(p.dcRunSelfTest() == 0);
        PhxDisplayCopyRequest r{}; r.version = 99;
        assert(p.callPlatformFunction(&setup, false, &r, nullptr, nullptr, nullptr) == kIOReturnBadArgument);
        r.version = PHX_DC_ABI_VERSION; r.scanoutPhys = 0x440000000ull; r.width = 1920; r.height = 1200; r.dstPitch = 7680;
        assert(p.callPlatformFunction(&setup, false, &r, nullptr, nullptr, nullptr) == 0 && r.status == 0 && gDcState == 1);
        IOMemoryDescriptor *f = frame(1920, 1200, 7680);
        PhxDisplayCopyRequest c{}; c.version = PHX_DC_ABI_VERSION; c.src = f; c.srcBytes = 7680ull * 1200; c.srcPitch = 7680; c.width = 1920; c.height = 1200;
        assert(p.callPlatformFunction(&copy, false, &c, nullptr, nullptr, nullptr) == 0 && c.status == 0 && scanoutHas(0, 1920, 1200, 7680));
        assert(p.callPlatformFunction(&other, false, &c, nullptr, nullptr, nullptr) == 0x2c7); ++cases; }
    printf("PASS: %d display-copy scenarios (header, production dcRun/dcSelfTest/displayCopySetup/displayCopy on a fake GPU)\n", cases);
    return 0;
}
'''


def main():
    consts = SOURCE[SOURCE.index('static constexpr uint64_t kFltOff'):]
    consts = consts[:consts.index(';') + 1]
    statics = block('static volatile SInt64 gDcCopies', '// No lock held but dcLock.')
    bodies = [method('IOReturn PhxBringup::dcRun('), method('bool PhxBringup::dcSelfTest()'),
              method('bool PhxBringup::dcEnsureContext()'), method('IOReturn PhxBringup::dcRunSelfTest()'),
              method('IOReturn PhxBringup::displayCopySetup('), method('IOReturn PhxBringup::displayCopy('),
              method('IOReturn PhxBringup::callPlatformFunction(')]
    src = (PRELUDE + '#include "phx_display_copy.h"\n#include "phx_display_copy_abi.h"\n' + consts + '\n' + CLASS + statics +
           '\n'.join(bodies) + TESTS)
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'dc.cpp', Path(d) / 'dc'
        c.write_text(src)
        r = subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-unused-variable',
                            '-Wno-unused-function', '-fsanitize=address,undefined', '-I', str(SRC), str(c), '-o', str(exe)],
                           capture_output=True, text=True)
        if r.returncode:
            print(r.stderr[-4000:])
            return 2
        r = subprocess.run([str(exe)], capture_output=True, text=True)
        print(r.stdout + r.stderr[-3000:], end='')
        return r.returncode


if __name__ == '__main__':
    sys.exit(main())
