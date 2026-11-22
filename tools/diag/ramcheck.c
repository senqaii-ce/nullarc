// RAM check for B-54 (orchestrator orch-18): address-dependent patterns and their inverses in private memory, written
// by one thread and verified by another. Stops at the first difference and records seed, offset and the 64 bytes
// expected, read, and read again after a cache flush. Never forces swap. No GPU, no installs.
//   ramcheck SECONDS MIB THREADS [SEED] [--inject OFFSET [LINE | TRANSIENT]]
//   --inject corrupts byte 3 at OFFSET (with LINE: of all 16 words of that cache line) in pass 1, for the self-test.
//   TRANSIENT damages only the compared value, as an error that is gone at the next read.
// exit 0 clean, 1 setup, 2 difference found, 3 incomplete (swap, memory pressure, signal)
// build: clang -O2 -Wall ramcheck.c -o ramcheck
#include <immintrin.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

enum { kLine = 64, kChunk = 1 << 20 };
static uint8_t *gMem;
static size_t gBytes;
static unsigned gThreads;
static uint64_t gSeed, gPass, gBadOff, gFirstOff, gFirst, gTransient = UINT64_MAX;
static atomic_int gBad, gStop;
static atomic_ullong gChecked;
static volatile sig_atomic_t gSignal;
static double gEnd;
static uint8_t gSeen[kLine], gAgain[kLine];

static void onSignal(int s) { gSignal = s; }

static double now(void) {
    return clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1e9;
}

static uint64_t pattern(uint64_t off) {     // each pair of passes: the pattern, then its inverse
    uint64_t x = (off >> 3) + gSeed + (gPass >> 1) * 0x9e3779b97f4a7c15ull;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ull;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebull;
    x ^= x >> 31;
    return (gPass & 1) ? ~x : x;
}

static void range(unsigned i, size_t *a, size_t *b) {
    const size_t each = gBytes / gThreads & ~(size_t)(kChunk - 1);
    *a = each * i;
    *b = i + 1 == gThreads ? gBytes : *a + each;
}

static void *writer(void *arg) {
    size_t a, b;
    range((unsigned)(uintptr_t)arg, &a, &b);
    for (size_t c = a; c < b && !atomic_load(&gStop); c += kChunk) {
        for (size_t o = c; o < c + kChunk && o < b; o += 8) *(volatile uint64_t *)(gMem + o) = pattern(o);
        if (gSignal || now() >= gEnd) atomic_store(&gStop, 1);
    }
    return NULL;
}

static void *reader(void *arg) {
    size_t a, b;
    range(((unsigned)(uintptr_t)arg + 1) % gThreads, &a, &b);      // never the thread that wrote it
    for (size_t c = a; c < b && !atomic_load(&gStop); c += kChunk) {
        size_t o = c;
        for (; o < c + kChunk && o < b; o += 8) {
            uint64_t got = *(volatile uint64_t *)(gMem + o);
            if (__builtin_expect(o == gTransient, 0) && gPass == 1) got ^= 0x5aull << 24;
            if (got == pattern(o)) continue;
            int none = 0;
            if (atomic_compare_exchange_strong(&gBad, &none, 1)) {
                gFirstOff = o;
                gFirst = got;       // the value that was compared: a transient error is gone at the next read
                gBadOff = o & ~(uint64_t)(kLine - 1);
                memcpy(gSeen, gMem + gBadOff, kLine);
                _mm_mfence();
                _mm_clflush(gMem + gBadOff);
                _mm_mfence();
                memcpy(gAgain, gMem + gBadOff, kLine);
            }
            atomic_store(&gStop, 1);
            return NULL;
        }
        atomic_fetch_add(&gChecked, o - c);
        if (gSignal || now() >= gEnd) atomic_store(&gStop, 1);
    }
    return NULL;
}

static int both(void *(*fn)(void *)) {
    pthread_t t[64];
    unsigned n = 0;
    for (; n < gThreads; n++)
        if (pthread_create(&t[n], NULL, fn, (void *)(uintptr_t)n)) { atomic_store(&gStop, 1); break; }
    for (unsigned i = 0; i < n; i++) pthread_join(t[i], NULL);
    return n == gThreads ? 0 : -1;
}

static int readSwap(uint64_t *v) {
    struct xsw_usage u;
    size_t n = sizeof u;
    if (sysctlbyname("vm.swapusage", &u, &n, NULL, 0)) return -1;
    *v = u.xsu_used;
    return 0;
}

static int readPressure(int *v) {
    size_t n = sizeof *v;
    return sysctlbyname("kern.memorystatus_vm_pressure_level", v, &n, NULL, 0) ? -1 : 0;
}

// Why the pass does not count as a check of RAM; NULL if it does.
static const char *condition(uint64_t swap0, uint64_t *swap, int *level) {
    if (readSwap(swap)) return "cannot read swap usage";
    if (readPressure(level)) return "cannot read memory pressure";
    if (*swap > swap0) return "swap grew";          // swapped pages no longer test RAM
    if (*level >= 4) return "critical memory pressure";
    return NULL;
}

static void hex(const char *name, const uint8_t *p) {
    printf("%s", name);
    for (int i = 0; i < kLine; i++) printf(" %02x", p[i]);
    printf("\n");
}

int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "usage: ramcheck SECONDS MIB THREADS [SEED] [--inject OFFSET [LINE]]\n"); return 1; }
    const double seconds = atof(argv[1]);
    gBytes = (size_t)strtoull(argv[2], NULL, 0) << 20;
    gThreads = (unsigned)atoi(argv[3]);
    gSeed = clock_gettime_nsec_np(CLOCK_REALTIME);
    uint64_t inject = UINT64_MAX;
    int line = 0, transient = 0;
    for (int i = 4; i < argc; i++) {
        if (!strcmp(argv[i], "--inject") && i + 1 < argc) {
            inject = strtoull(argv[++i], NULL, 0);
            if (i + 1 < argc && !strcmp(argv[i + 1], "LINE")) { line = 1; i++; }
            else if (i + 1 < argc && !strcmp(argv[i + 1], "TRANSIENT")) { transient = 1; i++; }
        } else gSeed = strtoull(argv[i], NULL, 0);
    }
    if (seconds <= 0 || gThreads < 2 || gThreads > 64 || gBytes < (size_t)gThreads * kChunk
        || (inject != UINT64_MAX && inject >= gBytes - kLine)) { fprintf(stderr, "bad arguments\n"); return 1; }
    gMem = mmap(NULL, gBytes, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (gMem == MAP_FAILED) { perror("mmap"); return 1; }
    if (transient) { gTransient = inject & ~7ull; inject = UINT64_MAX; }
    uint64_t swap0 = 0, swap = 0;
    int level = 0;
    if (readSwap(&swap0) || readPressure(&level)) { printf("INCOMPLETE: cannot read swap usage or memory pressure at start\n"); return 3; }
    const char *why = condition(swap0, &swap, &level);      // before any thread writes
    if (why) { printf("INCOMPLETE: %s at start\n", why); return 3; }
    signal(SIGINT, onSignal);
    signal(SIGTERM, onSignal);
    setvbuf(stdout, NULL, _IOLBF, 0);
    const double start = now();
    gEnd = start + seconds;
    printf("start seed=%llu bytes=%zu threads=%u seconds=%.0f swap_used=%llu pressure=%d\n", gSeed, gBytes, gThreads, seconds, swap0, level);
    uint64_t full = 0;
    for (gPass = 0; !atomic_load(&gStop); gPass++) {
        if (both(writer)) { why = "thread"; break; }
        if (atomic_load(&gStop)) break;
        if ((why = condition(swap0, &swap, &level))) break;
        if (gPass == 1 && inject != UINT64_MAX) {
            if (line) for (int w = 0; w < 16; w++) gMem[(inject & ~(uint64_t)(kLine - 1)) + w * 4 + 3] ^= 0x5a;
            else gMem[inject | 3] ^= 0x5a;
        }
        if (both(reader)) { why = "thread"; break; }
        if (!atomic_load(&gStop)) {
            if ((why = condition(swap0, &swap, &level))) break;
            full++;
            printf("pass %llu ok t=%.1f s verified=%llu swap_used=%llu pressure=%d\n", gPass, now() - start, atomic_load(&gChecked), swap, level);
        }
        if (atomic_load(&gStop)) break;                             // keep gPass for the report
    }
    if (atomic_load(&gBad)) {
        uint8_t want[kLine];
        for (int i = 0; i < kLine; i += 8) { const uint64_t v = pattern(gBadOff + i); memcpy(want + i, &v, 8); }
        unsigned lanes = 0, n = 0;
        for (int i = 0; i < kLine; i++) if (want[i] != gSeen[i]) { lanes |= 1u << (i & 3); n++; }
        printf("DIFFERENCE seed=%llu pass=%llu offset=%#llx va=%p bytes=%u lanes=%#x t=%.1f s wall=%ld\n", gSeed, gPass, gBadOff,
               (void *)(gMem + gBadOff), n, lanes, now() - start, (long)time(NULL));
        printf("first offset=%#llx expected=%016llx compared=%016llx\n", gFirstOff, pattern(gFirstOff), gFirst);
        hex("expected", want);
        hex("read    ", gSeen);
        hex("reread  ", gAgain);
        return 2;
    }
    if (!why && gSignal) why = "signal";
    if (!why) why = condition(swap0, &swap, &level);
    if (!why && !full) why = "no pass finished";
    if (why) { printf("INCOMPLETE: %s after %.1f s\n", why, now() - start); return 3; }
    printf("CLEAN passes=%llu verified=%llu t=%.1f s swap_used=%llu pressure=%d\n", full, atomic_load(&gChecked), now() - start, swap, level);
    return 0;
}
