// Finite-work client-close probe. Build as `mtlprobe` (the built-in test allowlist).
// clang -fobjc-arc -framework Foundation -framework Metal -framework QuartzCore
//   closeprobe.m -o mtlprobe
// Usage: mtlprobe allocated|host ITERATIONS JOBS wait|hold
// Calibrate one job first. A supervisor may SIGKILL ONLY this child after the
// driver log proves all jobs reached the native queue; commit alone is no proof.
// No GPU loop waits on the CPU. hold expires after 15 seconds and drains normally.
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

static unsigned parseBounded(const char *s, unsigned limit) {
    char *end = NULL;
    unsigned long n = strtoul(s, &end, 10);
    if (!*s || *end || n == 0 || n > limit) return 0;
    return (unsigned)n;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc != 5 || (strcmp(argv[1], "allocated") && strcmp(argv[1], "host")) ||
        (strcmp(argv[4], "wait") && strcmp(argv[4], "hold"))) return 64;
    const uint32_t iterations = parseBounded(argv[2], 50000000);
    const unsigned jobs = parseBounded(argv[3], 16);
    if (!iterations || !jobs) return 64;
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
        const size_t bytes = 65536;
        void *host = NULL;
        id<MTLBuffer> buffer;
        if (!strcmp(argv[1], "host")) {
            if (posix_memalign(&host, bytes, bytes)) return 3;
            memset(host, 0, bytes);
            // The owning process keeps these pages until exit. In the killed
            // case only the kernel descriptor/UPL can keep them alive afterwards.
            buffer = [dev newBufferWithBytesNoCopy:host length:bytes
                options:MTLResourceStorageModeShared deallocator:nil];
        } else buffer = [dev newBufferWithLength:bytes options:MTLResourceStorageModeShared];
        if (!buffer || !buffer.contents) return 4;
        memset(buffer.contents, 0, bytes);
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        if (!queue) return 5;
        NSMutableArray<id<MTLCommandBuffer>> *commands = [NSMutableArray new];
        for (unsigned i = 0; i < jobs; ++i) {
            id<MTLCommandBuffer> cb = [queue commandBuffer];
            id<MTLComputeCommandEncoder> encoder = [cb computeCommandEncoder];
            if (!cb || !encoder) return 6;
            [encoder setComputePipelineState:pipeline];
            [encoder setBuffer:buffer offset:256*i atIndex:0];
            [encoder setBytes:&iterations length:sizeof(iterations) atIndex:1];
            [encoder dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];
            [encoder endEncoding];
            [commands addObject:cb];
        }
        double start = CACurrentMediaTime();
        printf("START pid=%d backing=%s iterations=%u jobs=%u\n", getpid(), argv[1], iterations, jobs);
        for (id<MTLCommandBuffer> cb in commands) [cb commit];
        printf("COMMITTED jobs=%u elapsed=%.6f (Metal commit; verify native submission in driver log)\n",
               jobs, CACurrentMediaTime()-start);
        if (!strcmp(argv[4], "hold")) {
            printf("HOLD pid=%d timeout=15\n", getpid());
            while (CACurrentMediaTime()-start < 15) usleep(50000);
        }
        for (id<MTLCommandBuffer> cb in commands) [cb waitUntilCompleted];
        double elapsed = CACurrentMediaTime()-start;
        for (unsigned i = 0; i < jobs; ++i) {
            id<MTLCommandBuffer> cb = commands[i];
            uint32_t actual = *(uint32_t *)((char *)buffer.contents + 256*i);
            if (cb.status != MTLCommandBufferStatusCompleted || cb.error || actual != iterations) {
                fprintf(stderr, "FAIL job=%u status=%ld actual=%u expected=%u error=%s\n",
                        i, (long)cb.status, actual, iterations, cb.error.description.UTF8String);
                return 7;
            }
        }
        printf("PASS jobs=%u iterations=%u elapsed=%.6f per_job=%.6f backing=%s\n",
               jobs, iterations, elapsed, elapsed/jobs, argv[1]);
        // host is intentionally left for process teardown, after normal drain.
        return 0;
    }
}
