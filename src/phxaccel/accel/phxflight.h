// phxflight.h - PhxAccel's part of the flight record PhxBringup (build 49+) keeps in the UMA carve-out.
//
// PhxBringup decodes the whole record at boot and clears it before this kext loads; PhxAccel only writes its own
// part, through its own uncached mapping of the same physical page range:
//   carve-out + 0x0F000000 + 0x40   accel heartbeat (ns since boot), accel beats, accel event index
//                          + 0x40000 64 slots of 32 bytes: what this CPU is doing inside PhxAccel right now
//                          + 0x50000 2048 events of 32 bytes
// Slots are indexed by the CPU's initial APIC ID (CPUID 1, EBX 31:24), which needs no kernel symbol beyond the KPIs this
// kext already uses. A slot left set at a reset names the PhxAccel step that core never returned from.
#pragma once
#include <IOKit/IOLib.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <libkern/OSAtomic.h>
#include <kern/clock.h>

namespace phxflt {
static constexpr uint64_t kOff = 0x0F000000ull, kSize = 0x100000ull;
static constexpr uint32_t kSlots = 64, kEvts = 2048;
static constexpr uint32_t kSlotBase = 0x40000, kEvtBase = 0x50000, kHdrAccel = 0x40;
// what a slot names
enum : uint32_t { kVbl = 0x100, kIopCopy = 0x200, kBacklight = 0x300, kRefresh = 0x400, kAlias = 0x500 };
// event types
enum : uint16_t { kEvPower = 1, kEvFbEvent = 2, kEvIopFail = 3, kEvResume = 4, kEvAliasMap = 5 };
struct Slot { uint32_t what, state; uint64_t startNs, count, thread; };   // state 4 = accel
struct Evt { uint64_t ns; uint16_t cpu, type; uint32_t a; uint64_t b, c; };
struct HdrAccel { uint64_t hbNs, hbCount, evIdx; };

extern volatile uint8_t *gBase;   // defined in phxfb.cpp; NULL until init()

static inline unsigned cpu() {
    uint32_t a = 1, b, c = 0, d;
    __asm__ volatile("cpuid" : "+a"(a), "=b"(b), "+c"(c), "=d"(d));
    return (b >> 24) % kSlots;
}
static inline uint64_t ns() { uint64_t n; absolutetime_to_nanoseconds(mach_absolute_time(), &n); return n; }
static inline unsigned begin(uint32_t what) {
    if (!gBase) return kSlots;
    const unsigned c = cpu();
    volatile Slot *s = reinterpret_cast<volatile Slot *>(gBase + kSlotBase) + c;
    s->what = what;
    s->startNs = ns();
    s->thread = reinterpret_cast<uint64_t>(current_thread());
    s->state = 4;
    return c;
}
static inline void end(unsigned c) {
    if (c >= kSlots || !gBase) return;
    volatile Slot *s = reinterpret_cast<volatile Slot *>(gBase + kSlotBase) + c;
    s->state = 0;
    s->count = s->count + 1;
}
struct Scope {
    unsigned c;
    explicit Scope(uint32_t what) : c(begin(what)) {}
    ~Scope() { end(c); }
};
static inline void event(uint16_t type, uint32_t a, uint64_t b, uint64_t c) {
    if (!gBase) return;
    volatile HdrAccel *h = reinterpret_cast<volatile HdrAccel *>(gBase + kHdrAccel);
    const uint64_t i = static_cast<uint64_t>(OSIncrementAtomic64(reinterpret_cast<volatile SInt64 *>(&h->evIdx)));
    volatile Evt *e = reinterpret_cast<volatile Evt *>(gBase + kEvtBase) + (i % kEvts);
    e->ns = ns();
    e->cpu = static_cast<uint16_t>(cpu());
    e->type = type;
    e->a = a;
    e->b = b;
    e->c = c;
}
static inline void heartbeat() {
    if (!gBase) return;
    volatile HdrAccel *h = reinterpret_cast<volatile HdrAccel *>(gBase + kHdrAccel);
    h->hbNs = ns();
    h->hbCount = h->hbCount + 1;
}
// map the record once the carve-out's physical address is known (PhxBringup's phx-fb-phys)
void init(uint64_t carvePhys);
}  // namespace phxflt
