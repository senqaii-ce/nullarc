// Scan-out writers against PhxAMDFB::stop (orch-113). A writer enters before it is handed the scan-out's CPU view and
// leaves after its last store; stop() closes the gate, then waits for the writers to leave before it releases the
// mappings, and keeps them (leaks) if a writer never leaves. The enter side adds itself first and then reads the gate,
// the stop side closes the gate and then reads the count, both sequentially consistent: either stop sees the writer
// and waits, or the writer sees the gate closed and backs out. Plain C++ (no kernel calls): tests/phxaccel compiles it.
#pragma once

struct PhxScanoutGate {
    volatile int writers = 0;   // entered and not yet left
    volatile int closed = 0;
};

// true: entered, the caller must leave; false: the gate is closed and nothing was entered
static inline bool phxScanoutEnter(PhxScanoutGate *g)
{
    __atomic_add_fetch(&g->writers, 1, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&g->closed, __ATOMIC_SEQ_CST)) {
        __atomic_sub_fetch(&g->writers, 1, __ATOMIC_SEQ_CST);
        return false;
    }
    return true;
}
static inline void phxScanoutLeave(PhxScanoutGate *g) { __atomic_sub_fetch(&g->writers, 1, __ATOMIC_SEQ_CST); }
static inline void phxScanoutClose(PhxScanoutGate *g) { __atomic_store_n(&g->closed, 1, __ATOMIC_SEQ_CST); }
static inline bool phxScanoutIdle(const PhxScanoutGate *g) { return __atomic_load_n(&g->writers, __ATOMIC_SEQ_CST) <= 0; }
