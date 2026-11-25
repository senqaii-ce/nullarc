// B-54 late-write trap (orch-115, roadmap step 2). A buffer the driver allocated and never handed to user space
// (clientMemoryForType) has, once its GPU work retired, its mappings removed and the TLB flush acknowledged, no writer
// left. Before its pages go back to the OS they are filled with a pattern and held for kHoldNs; a change in that time is
// a late write (a GPU cache line written back after the page was released, or another DMA). The buffer is then never
// released, the first changed word is reported, and the caller stops new GPU work. Bounded: kSlots buffers and kBudget
// bytes at once; what does not fit is released at once and counted as skipped. Plain C++: tests/phxbringup compiles it.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace phxlate {

static constexpr uint32_t kSlots = 64;
static constexpr uint64_t kBudget = 64ull << 20;     // bytes held at once
static constexpr uint64_t kHoldNs = 2000000000ull;   // how long a released buffer is watched
static constexpr uint64_t kNone = ~0ull;

struct Entry {
    void *md;
    uint8_t *kva;
    uint64_t size, freedNs;
    int pid;
    uint32_t handle;
    bool used, hit;
};
struct Trap {
    Entry e[kSlots];
    uint64_t bytes;                                  // held now (hits included)
    uint64_t checkedPages, skippedPages, hits;
};

static inline uint32_t pattern(uint64_t off) { return 0x5AA5C33Cu ^ static_cast<uint32_t>((off >> 2) * 0x9E3779B1u); }

// Offers a released buffer. true: held (the caller must not release md); false: counted as skipped, release it now.
template <class Flush>
bool take(Trap &t, void *md, uint8_t *kva, uint64_t size, int pid, uint32_t handle, uint64_t now, Flush flush)
{
    const uint64_t pages = (size + 4095) / 4096;
    if (!md || !kva || !size || (size & 3) || size > kBudget || t.bytes + size > kBudget) {
        t.skippedPages += pages;
        return false;
    }
    for (uint32_t i = 0; i < kSlots; i++) {
        Entry &x = t.e[i];
        if (x.used)
            continue;
        for (uint64_t o = 0; o < size; o += 4)
            *reinterpret_cast<volatile uint32_t *>(kva + o) = pattern(o);
        for (uint64_t o = 0; o < size; o += 64)
            flush(kva + o);                          // the pattern in DRAM, not only in the CPU's cache
        x = Entry{md, kva, size, now, pid, handle, true, false};
        t.bytes += size;
        return true;
    }
    t.skippedPages += pages;
    return false;
}

// The first changed 32-bit word of a held buffer, kNone if intact. Lines are flushed first, so a write that reached
// DRAM behind the CPU's cache is seen.
template <class Flush>
uint64_t firstChange(const Entry &x, Flush flush, uint32_t *got)
{
    for (uint64_t o = 0; o < x.size; o += 64)
        flush(x.kva + o);
    for (uint64_t o = 0; o < x.size; o += 4) {
        const uint32_t v = *reinterpret_cast<const volatile uint32_t *>(x.kva + o);
        if (v != pattern(o)) {
            if (got)
                *got = v;
            return o;
        }
    }
    return kNone;
}

// Checks every held buffer whose time is up (all of them with force), in two passes: first every due buffer is
// compared, and a changed one is reported (report() may stop DMA) and kept for good; only then are the intact ones
// released, and only while canRelease() holds, so one late write anywhere keeps every held buffer, whatever the slot
// order, and once DMA is unsafe (that hit or an earlier stop) nothing held goes back, force included (orch-116).
// Returns the number released.
template <class Flush, class Release, class Report, class CanRelease>
uint32_t sweep(Trap &t, uint64_t now, bool force, Flush flush, Release release, Report report, CanRelease canRelease)
{
    bool intact[kSlots] = {};
    for (uint32_t i = 0; i < kSlots; i++) {
        Entry &x = t.e[i];
        if (!x.used || x.hit || (!force && now - x.freedNs < kHoldNs))
            continue;
        uint32_t got = 0;
        const uint64_t off = firstChange(x, flush, &got);
        if (off == kNone) {
            intact[i] = true;
            continue;
        }
        x.hit = true;
        t.hits++;
        report(x, off, got);
    }
    uint32_t released = 0;
    for (uint32_t i = 0; i < kSlots; i++) {
        if (!intact[i] || !canRelease())
            continue;
        Entry &x = t.e[i];
        t.checkedPages += (x.size + 4095) / 4096;
        t.bytes -= x.size;
        release(x.md);
        x = Entry{};
        released++;
    }
    return released;
}

}  // namespace phxlate
