// Bounded GPU probes for the kernel's hang recovery (PhxBringup hangCheck), submission back-pressure (B-44) and
// closed-client reclamation (B-40). Build as `mtlprobe` (the built-in test allowlist):
//   clang -fobjc-arc -framework Foundation -framework Metal -framework QuartzCore stallprobe.m -o mtlprobe
// Usage:
//   mtlprobe long ITERATIONS          one single-lane dispatch; the fence does not move until it ends
//   mtlprobe burst ITERATIONS JOBS [GATE]
//                                     JOBS short dispatches committed at once, then waited for; with GATE, the
//                                     device, pipeline and command buffers are prepared first, READY is printed,
//                                     and the commit waits (at most 30 s) until the file GATE exists
//   mtlprobe mark allocated|host ITERATIONS JOBS
//                                     like burst, in a buffer carrying the debug.phx_reclaim_probe marker (slot i at
//                                     256 * (i + 1), the expected value in the header), then HOLD: the process waits
//                                     15 s before draining, so a supervisor can kill it with the work still queued.
//                                     host = the process's own pages (direct host import), allocated = a 5 MiB Metal
//                                     buffer (above the plugin's pooling limit, so a BO of its own)
// Exit: 0 every job complete with the expected value; 10 any job failed or (burst/mark) partial; 11 the `long` job
// came back cut short, as the hang watchdog's kill leaves it (reported as completed without error, B-46).
// Every workload is finite: if recovery does nothing, `long` still ends by itself
// (~17.7 ns per iteration on the 780M), so a failed kill cannot wedge the GPU forever.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static NSString *const source = @"#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "kernel void finite(device atomic_uint *out [[buffer(0)]],\n"
    "                   constant uint &iterations [[buffer(1)]]) {\n"
    "  for (uint i=0; i<iterations; ++i)\n"
    "    atomic_fetch_add_explicit(out, 1u, memory_order_relaxed);\n"
    "}\n";

// PhxBringup's kReclaimMarker
static const char kReclaimMarker[16] = {'P', 'H', 'X', '-', 'R', 'E', 'C', 'L', 'A', 'I', 'M', '-', 'T', 'E', 'S', 'T'};

static unsigned long parseBounded(const char *s, unsigned long limit) {
    char *end = NULL;
    unsigned long n = strtoul(s, &end, 10);
    if (!*s || *end || n == 0 || n > limit) return 0;
    return n;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    const bool isLong = argc == 3 && !strcmp(argv[1], "long");
    const bool isBurst = (argc == 4 || argc == 5) && !strcmp(argv[1], "burst");
    const bool isMark = argc == 5 && !strcmp(argv[1], "mark") &&
                        (!strcmp(argv[2], "allocated") || !strcmp(argv[2], "host"));
    if (!isLong && !isBurst && !isMark) return 64;
    const char *gate = isBurst && argc == 5 ? argv[4] : NULL;
    const bool hostBacked = isMark && !strcmp(argv[2], "host");
    const char *iterArg = isMark ? argv[3] : argv[2];
    // long: at most ~16 s of GPU time unrecovered; burst: short jobs; mark: each job under the 3 s hang limit
    const uint32_t iterations =
        (uint32_t)parseBounded(iterArg, isLong ? 900000000ul : isMark ? 50000000ul : 2000000ul);
    const unsigned jobs = isLong ? 1 : (unsigned)parseBounded(isMark ? argv[4] : argv[3], isMark ? 16 : 64);
    if (!iterations || !jobs) return 64;
    // mark+allocated: above the plugin's 4 MiB pool limit (NVMTL_POOL_MAX), so the buffer is a BO of its own and
    // the marker sits at the BO's first byte, where debug.phx_reclaim_probe looks for it
    const size_t bytes = isMark && !hostBacked ? (5u << 20) : 65536;
    @autoreleasepool {
        id<MTLDevice> dev = nil;
        for (id<MTLDevice> candidate in MTLCopyAllDevices())
            if ([NSStringFromClass(candidate.class) hasPrefix:@"NVMTL"]) dev = candidate;
        if (!dev) { fprintf(stderr, "NVMTL device unavailable\n"); return 1; }
        NSError *error = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:source options:nil error:&error];
        id<MTLComputePipelineState> pipeline = lib ?
            [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"finite"] error:&error] : nil;
        if (!pipeline) { fprintf(stderr, "pipeline: %s\n", error.description.UTF8String); return 2; }
        id<MTLBuffer> buffer;
        if (hostBacked) {
            void *host = NULL;
            if (posix_memalign(&host, bytes, bytes)) return 3;
            memset(host, 0, bytes);
            // the process keeps these pages until exit; once it is killed only the kernel's hold keeps them
            buffer = [dev newBufferWithBytesNoCopy:host length:bytes options:MTLResourceStorageModeShared
                                       deallocator:nil];
        } else {
            buffer = [dev newBufferWithLength:bytes options:MTLResourceStorageModeShared];
        }
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        if (!buffer || !buffer.contents || !queue) return 3;
        memset(buffer.contents, 0, bytes);
        if (isMark) {
            memcpy(buffer.contents, kReclaimMarker, sizeof(kReclaimMarker));
            memcpy((char *)buffer.contents + 16, &jobs, 4);
            memcpy((char *)buffer.contents + 20, &iterations, 4);
        }
        const unsigned slot0 = isMark ? 1 : 0;
        NSMutableArray<id<MTLCommandBuffer>> *commands = [NSMutableArray new];
        for (unsigned i = 0; i < jobs; ++i) {
            id<MTLCommandBuffer> cb = [queue commandBuffer];
            id<MTLComputeCommandEncoder> encoder = [cb computeCommandEncoder];
            if (!cb || !encoder) return 4;
            [encoder setComputePipelineState:pipeline];
            [encoder setBuffer:buffer offset:256 * (i + slot0) atIndex:0];
            [encoder setBytes:&iterations length:sizeof(iterations) atIndex:1];
            [encoder dispatchThreadgroups:MTLSizeMake(1, 1, 1) threadsPerThreadgroup:MTLSizeMake(1, 1, 1)];
            [encoder endEncoding];
            [commands addObject:cb];
        }
        if (gate) {
            printf("READY pid=%d gate=%s\n", getpid(), gate);
            const double t0 = CACurrentMediaTime();
            while (access(gate, F_OK) != 0) {
                if (CACurrentMediaTime() - t0 > 30) { fprintf(stderr, "gate never opened\n"); return 5; }
                usleep(1000);
            }
        }
        const double start = CACurrentMediaTime();
        printf("START pid=%d mode=%s backing=%s iterations=%u jobs=%u wall=%.6f\n", getpid(), argv[1],
               hostBacked ? "host" : "allocated", iterations, jobs, [[NSDate date] timeIntervalSince1970]);
        for (id<MTLCommandBuffer> cb in commands) [cb commit];
        printf("COMMITTED jobs=%u elapsed=%.6f\n", jobs, CACurrentMediaTime() - start);
        if (isMark) {
            printf("HOLD pid=%d timeout=15\n", getpid());
            while (CACurrentMediaTime() - start < 15) usleep(50000);
        }
        unsigned ok = 0, partial = 0, failed = 0;
        double lastDone = 0;
        for (unsigned i = 0; i < jobs; ++i) {
            id<MTLCommandBuffer> cb = commands[i];
            [cb waitUntilCompleted];
            const double t = CACurrentMediaTime() - start;
            if (t > lastDone) lastDone = t;
            const uint32_t actual = *(uint32_t *)((char *)buffer.contents + 256 * (i + slot0));
            const bool complete = cb.status == MTLCommandBufferStatusCompleted && !cb.error;
            if (complete && actual == iterations) ok++;
            else if (complete) partial++;
            else failed++;
            if (isLong || !complete || actual != iterations)
                printf("JOB %u status=%ld counter=%u expected=%u done=%.6f error=%s\n", i, (long)cb.status, actual,
                       iterations, t, cb.error ? cb.error.description.UTF8String : "none");
        }
        printf("RESULT mode=%s ok=%u partial=%u failed=%u last_done=%.6f\n", argv[1], ok, partial, failed, lastDone);
        // A partial result is never success: burst/mark exit 10. Only `long`, the deliberate recovery experiment,
        // reports a cut-short job distinctly (11, B-46) so its supervisor can require it.
        if (failed) return 10;
        if (partial) return isLong ? 11 : 10;
        return 0;
    }
}
