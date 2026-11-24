// Key-to-panel latency, the panel side (orch-90): samples one rectangle of the panel's scan-out through PhxBringup's
// DBG_VRAM_READ (selector 102, as scanout_watch) as fast as it can and prints, per sample, the mach clock at the start
// and end of its read and, per pixel column of the rectangle, how many of its pixels are bright (any channel > 128),
// as one hex digit per column (0-f, capped): "<start_ns> <end_ns> <digits>". Paired with tools/anim/keypost, each typed
// letter's own character cell shows when the letter itself (not the cursor block) first reached the panel.
// Usage (root): scanlat x y w h seconds [pitch]   (scan-out XRGB at VRAM offset 0; pitch defaults to 1920 * 4)
#include <IOKit/IOKitLib.h>
#include <mach/mach_time.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static uint64_t now_ns(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom;
}

int main(int argc, char **argv)
{
    if (argc < 6) { fprintf(stderr, "usage: scanlat x y w h seconds [pitch]\n"); return 2; }
    const unsigned X = atoi(argv[1]), Y = atoi(argv[2]), W = atoi(argv[3]), H = atoi(argv[4]);
    const double secs = atof(argv[5]);
    const unsigned P = argc > 6 ? atoi(argv[6]) : 1920 * 4;
    if (!W || !H || W > 1920 || H > 15) { fprintf(stderr, "rectangle out of range (h at most 15 rows)\n"); return 2; }
    io_service_t s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("PhxBringup"));
    io_connect_t c = 0;
    if (!s || IOServiceOpen(s, mach_task_self(), 0x4E34384Eu, &c)) { fprintf(stderr, "open failed\n"); return 1; }
    uint64_t hin[2] = {1, 1u << 8}, hout[4];
    uint32_t hn = 4;
    if (IOConnectCallMethod(c, 0, hin, 2, NULL, 0, hout, &hn, NULL, NULL)) { fprintf(stderr, "hello failed\n"); return 1; }
    uint32_t *px = malloc((size_t)W * H * 4);
    char *line = malloc(W + 1);
    const uint64_t t0 = now_ns(), limit = (uint64_t)(secs * 1e9);
    while (now_ns() - t0 < limit) {
        const uint64_t a = now_ns();
        for (unsigned y = 0; y < H; y++)
            for (unsigned x = 0; x < W; x += 256) {
                const unsigned n = W - x < 256 ? W - x : 256;
                uint64_t in[2] = {(uint64_t)(Y + y) * P + (X + x) * 4ull, n};
                size_t outsz = n * 4;
                if (IOConnectCallMethod(c, 102, in, 2, NULL, 0, NULL, NULL, px + (size_t)y * W + x, &outsz)) {
                    fprintf(stderr, "read failed\n");
                    return 1;
                }
            }
        for (unsigned x = 0; x < W; x++) {
            unsigned n = 0;
            for (unsigned y = 0; y < H; y++) {
                const uint32_t v = px[(size_t)y * W + x];
                n += (v >> 16 & 255) > 128 || (v >> 8 & 255) > 128 || (v & 255) > 128;
            }
            line[x] = "0123456789abcdef"[n];
        }
        line[W] = 0;
        printf("%llu %llu %s\n", (unsigned long long)a, (unsigned long long)now_ns(), line);
    }
    fflush(stdout);
    return 0;
}
