// Panel-side timing for larger views (orch-93: System Settings panes, the Apps view): samples a rectangle of the
// scan-out through PhxBringup's DBG_VRAM_READ (selector 102), every `rowstep`-th row of it, as fast as it can, and
// prints per sample the mach clock at the start and end of its read and one FNV-1a hash of the rows read:
// "<start_ns> <end_ns> <hash>". The time a view reached its final look is the end of the first sample from which on
// the hash stays at its final value.
// Usage (root): scansig x y w h rowstep seconds [pitch]   (scan-out XRGB at VRAM offset 0; pitch defaults to 1920 * 4)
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
    if (argc < 7) { fprintf(stderr, "usage: scansig x y w h rowstep seconds [pitch]\n"); return 2; }
    const unsigned X = atoi(argv[1]), Y = atoi(argv[2]), W = atoi(argv[3]), H = atoi(argv[4]), S = atoi(argv[5]);
    const double secs = atof(argv[6]);
    const unsigned P = argc > 7 ? atoi(argv[7]) : 1920 * 4;
    if (!W || !H || !S || X + W > 1920 || Y + H > 1200) { fprintf(stderr, "rectangle out of the 1920x1200 panel\n"); return 2; }
    io_service_t s = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("PhxBringup"));
    io_connect_t c = 0;
    if (!s || IOServiceOpen(s, mach_task_self(), 0x4E34384Eu, &c)) { fprintf(stderr, "open failed\n"); return 1; }
    uint64_t hin[2] = {1, 1u << 8}, hout[4];
    uint32_t hn = 4;
    if (IOConnectCallMethod(c, 0, hin, 2, NULL, 0, hout, &hn, NULL, NULL)) { fprintf(stderr, "hello failed\n"); return 1; }
    uint32_t *px = malloc((size_t)W * 4);
    const uint64_t t0 = now_ns(), limit = (uint64_t)(secs * 1e9);
    while (now_ns() - t0 < limit) {
        const uint64_t a = now_ns();
        uint64_t h = 1469598103934665603ull;
        for (unsigned y = 0; y < H; y += S) {
            for (unsigned x = 0; x < W; x += 256) {
                const unsigned n = W - x < 256 ? W - x : 256;
                uint64_t in[2] = {(uint64_t)(Y + y) * P + (X + x) * 4ull, n};
                size_t outsz = n * 4;
                if (IOConnectCallMethod(c, 102, in, 2, NULL, 0, NULL, NULL, px + x, &outsz)) {
                    fprintf(stderr, "read failed\n");
                    return 1;
                }
            }
            for (unsigned x = 0; x < W; x++) h = (h ^ (px[x] & 0xffffff)) * 1099511628211ull;
        }
        printf("%llu %llu %016llx\n", (unsigned long long)a, (unsigned long long)now_ns(), (unsigned long long)h);
    }
    fflush(stdout);
    return 0;
}
