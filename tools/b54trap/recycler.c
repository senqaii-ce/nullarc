// recycler: B-54 trap for freshly allocated pages. The E25 watcher holds one wired region and was never hit, while a
// page-in buffer (a page fresh from the free list) was changed in RAM with the GPU on (2026-11-23). This process keeps
// taking fresh pages, fills them with a pattern unique to each chunk, checks them at the end of a short life and gives
// them back. No Metal, no IOKit: the GPU is never given this memory. On the first difference it records the page
// (offsets, byte lanes, old and new words, the whole page) and writes STOP as the watcher does, so the E25 runner halts.
//   recycler OUT TOTAL_MIB CHUNK_KIB STEP_MS LIMIT_S    exit 0 ended, 3 difference found, 2 could not run
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#ifndef RECYCLE_HOOK
#define RECYCLE_HOOK(chunks, n, step)       // the self-test damages a live chunk here; empty in the real binary
#endif

typedef struct { uint64_t *p; uint64_t gen, born; } chunk_t;

static uint64_t uptime_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static uint64_t pattern(uint64_t gen, uint64_t i) {
    return 0xB54C5A5AC3C30000ull ^ (gen << 24) ^ ((i + 1) * 0x9E3779B97F4A7C15ull);
}

static int put(int fd, const char *text) {
    size_t n = strlen(text);
    while (n) {
        ssize_t w = write(fd, text, n);
        if (w < 0 && errno == EINTR) continue;
        if (w <= 0) return -1;
        text += w; n -= (size_t)w;
    }
    return 0;
}

static void publish(const char *dir, const char *name, const char *text, int sync) {
    char path[1024], temp[1024];
    snprintf(path, sizeof path, "%s/%s", dir, name);
    snprintf(temp, sizeof temp, "%s/%s.recycler", dir, name);
    int fd = open(temp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return;
    put(fd, text);
    if (sync) fsync(fd);
    close(fd);
    rename(temp, path);
}

// The record of one changed page: where, how old the chunk was, which byte lanes of the 32-bit words changed, the
// first changed words and the whole page as it reads now (hex), so the data can be recognised (pixels, ring words...).
static int found(const char *dir, const chunk_t *c, size_t words_per_chunk, size_t index, uint64_t value,
                 uint64_t step, uint64_t at) {
    signal(SIGTERM, SIG_IGN);           // the runner or a shutdown may end us now: the record is written first
    const volatile uint64_t *w = c->p;
    const uint64_t again = w[index];
    const size_t page = index / 512, first = page * 512;
    unsigned lanes = 0, changed = 0;
    static char text[64 * 1024];
    struct timeval wall;
    gettimeofday(&wall, NULL);
    for (size_t i = first; i < first + 512 && i < words_per_chunk; i++) {
        const uint64_t d = w[i] ^ pattern(c->gen, i);
        if (!d) continue;
        changed++;
        for (int b = 0; b < 8; b++)
            if ((d >> (8 * b)) & 0xff) lanes |= 1u << (b & 3);
    }
    int n = snprintf(text, sizeof text,
                     "{\"event\":\"difference\",\"source\":\"recycler\",\"ns\":%llu,\"wall\":%ld.%06d,\"step\":%llu,"
                     "\"gen\":%llu,\"age_ms\":%llu,\"address\":\"%p\",\"offset\":%llu,\"page\":%zu,"
                     "\"expected\":\"0x%016llx\",\"first_read\":\"0x%016llx\",\"second_read\":\"0x%016llx\","
                     "\"changed_words_in_page\":%u,\"byte_lanes_32\":\"0x%x\",\"words\":[",
                     (unsigned long long)at, (long)wall.tv_sec, (int)wall.tv_usec, (unsigned long long)step,
                     (unsigned long long)c->gen, (unsigned long long)((at - c->born) / 1000000ull),
                     (const void *)(w + index), (unsigned long long)(index * 8), page,
                     (unsigned long long)pattern(c->gen, index), (unsigned long long)value,
                     (unsigned long long)again, changed, lanes);
    unsigned listed = 0;
    for (size_t i = first; i < first + 512 && listed < 32 && n < (int)sizeof text - 200; i++) {
        const uint64_t v = w[i];
        if (v == pattern(c->gen, i)) continue;
        n += snprintf(text + n, sizeof text - n, "%s[%zu,\"0x%016llx\",\"0x%016llx\"]", listed ? "," : "",
                      (i - first) * 8, (unsigned long long)pattern(c->gen, i), (unsigned long long)v);
        listed++;
    }
    n += snprintf(text + n, sizeof text - n, "],\"page_hex\":\"");
    for (size_t i = first; i < first + 512 && i < words_per_chunk && n < (int)sizeof text - 40; i++)
        n += snprintf(text + n, sizeof text - n, "%016llx", (unsigned long long)w[i]);
    snprintf(text + n, sizeof text - n, "\"}\n");
    publish(dir, "STOP", text, 0);                  // STOP first: nothing new may start while the record is flushed
    publish(dir, "recycle-diff.json", text, 1);
    fputs("recycler: difference found\n", stderr);
    return 3;
}

static int fill(chunk_t *c, size_t bytes, uint64_t gen) {
    void *p = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (p == MAP_FAILED) return -1;
    c->p = p; c->gen = gen; c->born = uptime_ns();
    for (size_t i = 0; i < bytes / 8; i++) c->p[i] = pattern(gen, i);
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage: recycler OUT TOTAL_MIB CHUNK_KIB STEP_MS LIMIT_S\n"); return 2; }
    const char *dir = argv[1];
    const uint64_t total = strtoull(argv[2], NULL, 10) << 20, bytes = strtoull(argv[3], NULL, 10) << 10;
    const uint64_t step_ns = strtoull(argv[4], NULL, 10) * 1000000ull;
    const uint64_t until = uptime_ns() + strtoull(argv[5], NULL, 10) * 1000000000ull;
    if (!bytes || bytes % 4096 || !total || total > (4096ull << 20) || total % bytes || !step_ns) {
        fprintf(stderr, "bad sizes or step\n"); return 2;
    }
    const size_t n = total / bytes, words = bytes / 8;
    chunk_t *chunks = calloc(n, sizeof *chunks);
    if (!chunks) return 2;
    const pid_t parent = getppid();
    char path[1024], line[400];
    snprintf(path, sizeof path, "%s/recycle.jsonl", dir);
    const int log = open(path, O_WRONLY | O_CREAT | O_EXCL | O_APPEND, 0644);
    if (log < 0) { perror("recycle.jsonl"); return 2; }
    uint64_t gen = 1;
    for (size_t k = 0; k < n; k++)
        if (fill(&chunks[k], bytes, gen++)) { perror("mmap"); return 2; }
    snprintf(line, sizeof line, "{\"event\":\"filled\",\"ns\":%llu,\"total\":%llu,\"chunk\":%llu,\"chunks\":%zu,\"pid\":%d}\n",
             (unsigned long long)uptime_ns(), (unsigned long long)total, (unsigned long long)bytes, n, getpid());
    if (put(log, line) || fsync(log)) { perror("log"); return 2; }

    uint64_t checked = 0, begun = uptime_ns();
    for (uint64_t step = 1; getppid() == parent && uptime_ns() < until; step++) {
        const uint64_t t0 = uptime_ns();
        RECYCLE_HOOK(chunks, n, step);
        chunk_t *c = &chunks[(step - 1) % n];
        const volatile uint64_t *w = c->p;
        for (size_t i = 0; i < words; i++) {
            const uint64_t v = w[i];            // the one read that is judged and recorded
            if (v != pattern(c->gen, i)) return found(dir, c, words, i, v, step, uptime_ns());
        }
        checked += bytes;
        munmap(c->p, bytes);                    // back to the free list ...
        if (fill(c, bytes, gen++)) { perror("mmap"); return 2; }   // ... and fresh pages from it
        if (step % n == 0) {
            const uint64_t now = uptime_ns();
            snprintf(line, sizeof line, "{\"event\":\"pass\",\"step\":%llu,\"start_ns\":%llu,\"end_ns\":%llu,\"checked\":%llu}\n",
                     (unsigned long long)step, (unsigned long long)begun, (unsigned long long)now,
                     (unsigned long long)checked);
            if (put(log, line) || fsync(log)) { perror("log"); return 2; }
            begun = now;
        }
        const uint64_t spent = uptime_ns() - t0;
        if (spent < step_ns) usleep((useconds_t)((step_ns - spent) / 1000));
    }
    return 0;
}
