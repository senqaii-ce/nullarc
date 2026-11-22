#!/usr/bin/env python3
"""Run PhxAccel's copied-frame source cache (nvMdPrepLock/nvMdPrepare/nvMdComplete, NVDisplayPipe::iopLock,
iopSrcRelease, iopDropSources, iopMapSurface and the NVIopSrcHold guard) with fake descriptors and maps, real mutexes and
real atomics: every successful prepare() meets exactly one complete(); prepare()/complete() never overlap on one
descriptor; a source evicted or dropped while a copy holds it stays prepared and mapped until that copy lets go; failed
prepares, failed or short or zero-address maps leave nothing behind; releasing a source never touches its pipe
(B-47, E23). No kext is loaded and nothing privileged is touched.
PHX_IOP_SOURCE can point at an older nvrm-accel.cpp: it lacks these functions, so the harness rejects it.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('PHX_IOP_SOURCE', ROOT / 'src/phxaccel/accel/nvrm-accel.cpp')).read_text()


def block(signature):
    start = SOURCE.index(signature)
    brace = SOURCE.index('{', start)
    depth, end = 1, brace + 1
    while depth:
        depth += (SOURCE[end] == '{') - (SOURCE[end] == '}')
        end += 1
    if signature.startswith('struct '):
        end = SOURCE.index(';', end) + 1
    return SOURCE[start:end]


bodies = '\n\n'.join(block(s) for s in [
    'static IOLock *nvMdPrepLock(',
    'static IOReturn nvMdPrepare(',
    'static void nvMdComplete(',
    'IOLock *NVDisplayPipe::iopLock(',
    'void NVDisplayPipe::iopSrcRelease(',
    'void NVDisplayPipe::iopDropSources(',
    'NVDisplayPipe::NVIopSrcRef *NVDisplayPipe::iopMapSurface(',
    'struct NVIopSrcHold {',
])

HARNESS = r'''
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <thread>
#include <vector>
typedef int32_t SInt32; typedef int64_t SInt64; typedef int IOReturn; typedef unsigned IODirection;
static const IOReturn kIOReturnSuccess = 0, kIOReturnNoMemory = 1;
static const unsigned kIOMapReadOnly = 0x1000, kIODirectionNone = 0;
static std::atomic<int> fails{0};
#define CHECK(c, what) do { if (c) printf("ok   %s\n", what); else { printf("FAIL %s\n", what); fails++; } } while (0)
static std::atomic<int> allocs{0}, frees{0}, lockAllocs{0};
struct IOLock { std::mutex m; };
static IOLock *IOLockAlloc() { lockAllocs++; return new IOLock(); }
static void IOLockFree(IOLock *l) { delete l; }
static void IOLockLock(IOLock *l) { l->m.lock(); }
static void IOLockUnlock(IOLock *l) { l->m.unlock(); }
static void *IOMalloc(size_t n) { allocs++; return calloc(1, n); }
static void IOFree(void *p, size_t) { frees++; free(p); }
static bool OSCompareAndSwapPtr(void *o, void *n, void * volatile *a) { return __atomic_compare_exchange_n(a, &o, n, false, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST); }
static SInt32 OSIncrementAtomic(volatile SInt32 *v) { return __atomic_fetch_add(v, 1, __ATOMIC_SEQ_CST); }
static SInt32 OSDecrementAtomic(volatile SInt32 *v) { return __atomic_fetch_sub(v, 1, __ATOMIC_SEQ_CST); }
static SInt64 OSIncrementAtomic64(volatile SInt64 *v) { return __atomic_fetch_add(v, 1, __ATOMIC_SEQ_CST); }
static SInt64 OSAddAtomic64(SInt64 d, volatile SInt64 *v) { return __atomic_fetch_add(v, d, __ATOMIC_SEQ_CST); }
#define NVIOPLOG(...) do {} while (0)
struct IOMemoryDescriptor;
struct IOMemoryMap {
    unsigned long long len; uintptr_t va; IOMemoryDescriptor *owner;
    unsigned long long getLength() const { return len; }
    uintptr_t getVirtualAddress() const { return va; }
    void release();
};
struct IOMemoryDescriptor {
    unsigned long long len;
    std::atomic<int> prepares{0}, completes{0}, refs{1}, inside{0}, overlaps{0}, maps{0};
    bool failPrepare = false, failMap = false; unsigned long long shortMap = 0; uintptr_t va = 0x1000;
    explicit IOMemoryDescriptor(unsigned long long l) : len(l) {}
    unsigned long long getLength() const { return len; }
    void enter() { if (inside.fetch_add(1)) overlaps++; std::this_thread::sleep_for(std::chrono::microseconds(20)); inside.fetch_sub(1); }
    IOReturn prepare(IODirection) { if (failPrepare) return 1; enter(); prepares++; return kIOReturnSuccess; }
    void complete(IODirection) { enter(); if (++completes > prepares.load()) { printf("FAIL complete() without prepare()\n"); fails++; } }
    IOMemoryMap *map(unsigned) { if (failMap) return nullptr; maps++; return new IOMemoryMap{shortMap ? shortMap : len, va, this}; }
    void retain() { refs++; }
    void release() { refs--; }
    bool balanced() const { return prepares.load() == completes.load() && refs.load() == 1 && maps.load() == 0 && overlaps.load() == 0; }
};
void IOMemoryMap::release() { owner->maps--; delete this; }
static IOLock *gNVMdPrepLock;
static SInt64 gCntIopSrcMaps, gCntIopSrcBusyEvict;
struct NVDisplayPipe {
    enum { kIopSrcSlots = 4 };
    struct NVIopSrcRef { IOMemoryDescriptor *md; IOMemoryMap *map; unsigned id; uint32_t gen; volatile SInt32 refs; };
    struct NVIopSrc { NVIopSrcRef *ref; } fIopSrc[kIopSrcSlots];
    unsigned fIopNext; uint64_t fIopVblSeq; IOLock *fIopLock; uint32_t fIopGen;
    IOLock      *iopLock();
    NVIopSrcRef *iopMapSurface(unsigned id, IOMemoryDescriptor *md, unsigned long long need, bool *fresh);
    static void  iopSrcRelease(NVIopSrcRef *r);
    void         iopDropSources();
};
BODIES
static const unsigned long long need = 1920ull * 1200 * 4;
static IOMemoryDescriptor *mk() { return new IOMemoryDescriptor(need); }
int main() {
    NVDisplayPipe p; memset(&p, 0, sizeof p);
    IOMemoryDescriptor &a = *mk(), &b = *mk(), &c = *mk(), &d = *mk(), &e = *mk();
    {   // 1. new source, then a cached hit
        bool fresh = false;
        { NVIopSrcHold h; h.r = p.iopMapSurface(1, &a, need, &fresh); CHECK(h.r && fresh && h.r->refs == 2, "1a new source: cache + caller hold it"); }
        CHECK(a.prepares == 1 && a.completes == 0 && a.maps == 1, "1b the cache keeps it prepared and mapped after the copy");
        { NVIopSrcHold h; h.r = p.iopMapSurface(1, &a, need, &fresh); CHECK(h.r && !fresh && a.prepares == 1, "1c a second copy reuses it (no new prepare)"); }
    }
    {   // 2. eviction while a copy still reads the source
        NVIopSrcHold reader; bool fresh = false;
        reader.r = p.iopMapSurface(1, &a, need, &fresh);
        CHECK(reader.r && !fresh, "2a a copy holds source 1");
        IOMemoryDescriptor *m[] = {&b, &c, &d, &e};
        for (unsigned i = 0; i < 4; i++) { NVIopSrcHold h; h.r = p.iopMapSurface(2 + i, m[i], need, &fresh); }
        CHECK(a.completes == 0 && a.maps == 1 && a.prepares == 1, "2b evicted from the cache but still prepared and mapped for the copy");
        CHECK(gCntIopSrcBusyEvict == 1, "2c the eviction under a reader is counted");
    }
    CHECK(a.balanced(), "2d the copy's release completes, unmaps and releases source 1");
    {   // 3. failure paths
        bool fresh = true;
        IOMemoryDescriptor f(need); f.failPrepare = true;
        CHECK(!p.iopMapSurface(9, &f, need, &fresh) && !fresh && f.prepares == 0 && f.completes == 0, "3a failed prepare: nothing to complete");
        IOMemoryDescriptor g(need); g.failMap = true;
        CHECK(!p.iopMapSurface(10, &g, need, &fresh) && g.balanced() && g.prepares == 1, "3b failed map: the prepare is completed");
        IOMemoryDescriptor h2(need); h2.shortMap = need / 2;
        CHECK(!p.iopMapSurface(11, &h2, need, &fresh) && h2.balanced() && h2.prepares == 1, "3c short map: unmapped and completed");
        IOMemoryDescriptor z(need); z.va = 0;
        CHECK(!p.iopMapSurface(12, &z, need, &fresh) && z.balanced() && z.prepares == 1, "3d zero-address map: unmapped and completed, not cached");
        IOMemoryDescriptor tiny(need / 2);
        CHECK(!p.iopMapSurface(13, &tiny, need, &fresh) && tiny.prepares == 0, "3e too-small descriptor: never prepared");
    }
    {   // 4. close path with and without a reader
        NVIopSrcHold reader; bool fresh = false;
        reader.r = p.iopMapSurface(5, &e, need, &fresh);
        const long before = gCntIopSrcBusyEvict;
        p.iopDropSources();
        CHECK(e.completes == 0 && e.maps == 1, "4a drop while a copy reads: source kept for that copy");
        CHECK(gCntIopSrcBusyEvict == before + 1, "4b the busy drop is counted");
        CHECK(b.balanced() && c.balanced() && d.balanced(), "4c idle sources completed and released by the drop");
        // free(): the pipe's lock goes; the copy's later release must not need the pipe
        IOLockFree(p.fIopLock); p.fIopLock = nullptr;
    }
    CHECK(e.balanced(), "4d the copy releases its source after the pipe's lock is gone (a source never touches its pipe)");
    {   // 5. concurrency: copies on several threads, same and different surfaces, misses racing and evictions
        NVDisplayPipe q; memset(&q, 0, sizeof q);
        std::vector<IOMemoryDescriptor *> mds; for (int i = 0; i < 6; i++) mds.push_back(mk());
        std::atomic<int> nulls{0};
        std::vector<std::thread> ts;
        for (int t = 0; t < 8; t++) ts.emplace_back([&, t] {
            for (int k = 0; k < 400; k++) {
                const unsigned i = (t < 4) ? 0 : (unsigned)((k + t) % 6);   // four threads race on surface 0
                bool fresh = false;
                NVIopSrcHold h; h.r = q.iopMapSurface(100 + i, mds[i], need, &fresh);
                if (!h.r) { nulls++; continue; }
                if (h.r->md != mds[i] || !h.r->map->getVirtualAddress()) { printf("FAIL wrong source\n"); fails++; }
                std::this_thread::sleep_for(std::chrono::microseconds(30));   // the copy
            }
        });
        for (auto &th : ts) th.join();
        q.iopDropSources();
        bool ok = true; int overl = 0;
        for (auto *m : mds) { ok = ok && m->balanced(); overl += m->overlaps; }
        CHECK(nulls == 0, "5a every concurrent copy got its source");
        CHECK(overl == 0, "5b prepare()/complete() never overlapped on one descriptor");
        CHECK(ok, "5c all concurrent sources completed, unmapped and released after the drop");
        if (q.fIopLock) IOLockFree(q.fIopLock);
        for (auto *m : mds) delete m;
    }
    CHECK(allocs == frees, "6  every source record freed");
    printf("busy evictions %lld, maps made %d\n", (long long)gCntIopSrcBusyEvict, (int)allocs);
    printf("%s: %d failure(s)\n", fails ? "FAILED" : "PASSED", (int)fails);
    return fails ? 1 : 0;
}
'''

with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / 'iop_source.cpp'
    src.write_text(HARNESS.replace('BODIES', bodies))
    exe = Path(tmp) / 'iop_source'
    subprocess.run(['c++', '-std=c++17', '-O1', '-Wall', '-Wno-unused-variable', '-Wno-unused-function', '-pthread',
                    '-fsanitize=thread', '-o', str(exe), str(src)], check=True)
    r = subprocess.run([str(exe)])
    raise SystemExit(r.returncode)
