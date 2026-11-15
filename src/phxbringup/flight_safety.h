// Nonblocking ownership and commit helpers shared by both flight-record writers.
// Locks live in cached kernel RAM, never in the uncached persistent carve-out.
#pragma once
namespace flight_safety {
inline bool claim(volatile unsigned *lock) {
    unsigned expected = 0;
    return __atomic_compare_exchange_n(lock, &expected, 1, false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED);
}
inline void release(volatile unsigned *lock) { __atomic_store_n(lock, 0, __ATOMIC_RELEASE); }
inline void barrier() { __asm__ __volatile__("mfence" ::: "memory"); }
inline void invalidate(volatile unsigned long long *commit) { *commit = 0; barrier(); }
inline void publish(volatile unsigned long long *commit, unsigned long long sequence) {
    barrier(); *commit = sequence + 1; barrier();
}
}
