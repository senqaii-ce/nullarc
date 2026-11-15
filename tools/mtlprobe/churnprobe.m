// Resource churn for the RX16 desktop-freeze hunt (2026-11-15): a compositor's create / map / use / free traffic
// without a display. Each round allocates resources of random sizes - pooled (<= 4 MiB) and dedicated Shared buffers,
// Private buffers, and IOSurface-backed textures (the host-import path WindowServer uses for app windows) - fills them
// on the GPU, copies between them, keeps up to IN_FLIGHT command buffers outstanding and drops its references while
// that work may still run. Every PHASE seconds it drains everything and reads the driver's GPU memory total
// (debug.phx_mem_bytes) to show whether memory returns to its baseline. Verified results are checked on the CPU.
// Build as `mtlprobe` (the built-in test allowlist):
//   clang -fobjc-arc -framework Foundation -framework Metal -framework IOSurface -framework QuartzCore churnprobe.m -o mtlprobe
// Usage: mtlprobe SECONDS [PHASE_SECONDS] [SEED]
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>

static NSString *const source = @"#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "kernel void fill(device uint *dst [[buffer(0)]], constant uint2 &p [[buffer(1)]], uint i [[thread_position_in_grid]]) {\n"
    "  if (i < p.x) dst[i] = i * 2654435761u ^ p.y;\n"
    "}\n";

static uint32_t expect(uint32_t i, uint32_t salt) { return i * 2654435761u ^ salt; }

static long long memBytes(void) {
    long long v = -1;
    size_t n = sizeof v;
    if (sysctlbyname("debug.phx_mem_bytes", &v, &n, NULL, 0) != 0) return -1;
    return v;
}

static uint32_t rnd(uint64_t *s) { *s = *s * 6364136223846793005ull + 1442695040888963407ull; return (uint32_t)(*s >> 33); }

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc < 2 || argc > 4) return 64;
    const double seconds = atof(argv[1]), phase = argc >= 3 ? atof(argv[2]) : 30;
    uint64_t seed = argc >= 4 ? strtoull(argv[3], NULL, 10) : 12345;
    if (!(seconds > 0 && seconds <= 7200) || !(phase >= 5)) return 64;
    enum { kInFlight = 4 };
    @autoreleasepool {
        id<MTLDevice> dev = nil;
        for (id<MTLDevice> candidate in MTLCopyAllDevices())
            if ([NSStringFromClass(candidate.class) hasPrefix:@"NVMTL"]) dev = candidate;
        if (!dev) { fprintf(stderr, "NVMTL device unavailable\n"); return 1; }
        NSError *error = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:source options:nil error:&error];
        id<MTLComputePipelineState> fill = lib ? [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"fill"] error:&error] : nil;
        if (!fill) { fprintf(stderr, "pipeline: %s\n", error.description.UTF8String); return 2; }
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        const NSUInteger group = fill.maxTotalThreadsPerThreadgroup < 256 ? fill.maxTotalThreadsPerThreadgroup : 256;
        const double start = CACurrentMediaTime();
        const long long base0 = memBytes();
        long long baseline = -1, maxGrowth = 0;
        printf("START pid=%d seconds=%.0f phase=%.0f seed=%llu mem=%lld\n", getpid(), seconds, phase, seed, base0);
        uint64_t rounds = 0, failed = 0, mismatched = 0, checks = 0, surfaces = 0, buffers = 0;
        double nextPhase = phase;
        NSMutableArray<id<MTLCommandBuffer>> *flight = [NSMutableArray new];
        while (CACurrentMediaTime() - start < seconds) {
            @autoreleasepool {
                // a round: 3-8 resources, filled, copied in a chain, the last one checked when it completes
                const unsigned count = 3 + rnd(&seed) % 6;
                NSMutableArray<id<MTLBuffer>> *bufs = [NSMutableArray new];
                NSMutableArray *keep = [NSMutableArray new];
                const uint32_t salt = rnd(&seed);
                uint32_t words = 0;
                id<MTLCommandBuffer> cb = [queue commandBuffer];
                for (unsigned k = 0; k < count; k++) {
                    const unsigned kind = rnd(&seed) % 4;
                    // 64 KiB .. 24 MiB, in 4 KiB steps
                    const uint32_t bytes = (16 + rnd(&seed) % (6 * 1024)) * 4096u;
                    if (kind == 3) {   // an IOSurface the GPU writes through a texture, as an app window's backing store
                        const int w = 256 + (int)(rnd(&seed) % 1792), h = 256 + (int)(rnd(&seed) % 1024);
                        IOSurfaceRef s = IOSurfaceCreate((__bridge CFDictionaryRef)@{
                            (id)kIOSurfaceWidth: @(w), (id)kIOSurfaceHeight: @(h), (id)kIOSurfaceBytesPerElement: @4,
                            (id)kIOSurfacePixelFormat: @((uint32_t)'BGRA')});
                        if (!s) continue;
                        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                                       width:w height:h mipmapped:NO];
                        td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget;
                        td.storageMode = MTLStorageModeShared;
                        id<MTLTexture> t = [dev newTextureWithDescriptor:td iosurface:s plane:0];
                        if (t) {
                            id<MTLBuffer> src = [dev newBufferWithLength:(NSUInteger)w * h * 4 options:MTLResourceStorageModeShared];
                            id<MTLComputeCommandEncoder> e = [cb computeCommandEncoder];
                            const uint32_t p[2] = {(uint32_t)(w * h), salt};
                            [e setComputePipelineState:fill];
                            [e setBuffer:src offset:0 atIndex:0];
                            [e setBytes:p length:sizeof p atIndex:1];
                            [e dispatchThreadgroups:MTLSizeMake(((NSUInteger)w * h + group - 1) / group, 1, 1)
                                threadsPerThreadgroup:MTLSizeMake(group, 1, 1)];
                            [e endEncoding];
                            id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
                            [b copyFromBuffer:src sourceOffset:0 sourceBytesPerRow:(NSUInteger)w * 4 sourceBytesPerImage:(NSUInteger)w * h * 4
                                   sourceSize:MTLSizeMake(w, h, 1) toTexture:t destinationSlice:0 destinationLevel:0
                            destinationOrigin:MTLOriginMake(0, 0, 0)];
                            [b endEncoding];
                            [keep addObject:t];
                            [keep addObject:src];
                            surfaces++;
                        }
                        CFRelease(s);   // the texture keeps the surface; dropped with the round
                        continue;
                    }
                    const MTLResourceOptions opt = kind == 2 ? MTLResourceStorageModePrivate : MTLResourceStorageModeShared;
                    const uint32_t size = kind == 0 ? (bytes % (4u << 20)) + 65536 : bytes;   // kind 0: pool-sized
                    id<MTLBuffer> buf = [dev newBufferWithLength:size options:opt];
                    if (!buf) continue;
                    [bufs addObject:buf];
                    buffers++;
                }
                // fill the first buffer, copy along the chain into the last Shared one, check it on completion
                id<MTLBuffer> check = nil;
                for (id<MTLBuffer> b in bufs) if (b.storageMode == MTLStorageModeShared) check = b;
                if (bufs.count && check) {
                    uint32_t minBytes = UINT32_MAX;
                    for (id<MTLBuffer> b in bufs) if (b.length < minBytes) minBytes = (uint32_t)b.length;
                    words = minBytes / 4;
                    id<MTLComputeCommandEncoder> e = [cb computeCommandEncoder];
                    const uint32_t p[2] = {words, salt};
                    [e setComputePipelineState:fill];
                    [e setBuffer:bufs[0] offset:0 atIndex:0];
                    [e setBytes:p length:sizeof p atIndex:1];
                    [e dispatchThreadgroups:MTLSizeMake((words + group - 1) / group, 1, 1) threadsPerThreadgroup:MTLSizeMake(group, 1, 1)];
                    [e endEncoding];
                    id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
                    for (NSUInteger k = 1; k < bufs.count; k++)
                        [b copyFromBuffer:bufs[k - 1] sourceOffset:0 toBuffer:bufs[k] destinationOffset:0 size:(NSUInteger)words * 4];
                    if (bufs.lastObject != check)
                        [b copyFromBuffer:bufs.lastObject sourceOffset:0 toBuffer:check destinationOffset:0 size:(NSUInteger)words * 4];
                    [b endEncoding];
                }
                __block uint64_t *mis = &mismatched, *chk = &checks, *fail = &failed;
                id<MTLBuffer> verify = check;
                const uint32_t vwords = words, vsalt = salt;
                [cb addCompletedHandler:^(id<MTLCommandBuffer> done) {
                    if (done.status != MTLCommandBufferStatusCompleted || done.error) { __atomic_add_fetch(fail, 1, __ATOMIC_RELAXED); return; }
                    if (!verify || !vwords) return;
                    const uint32_t *v = (const uint32_t *)verify.contents;
                    for (uint32_t i = 0; i < 32; i++) {
                        const uint32_t at = (uint32_t)(((uint64_t)i * 2654435761u) % vwords);
                        __atomic_add_fetch(chk, 1, __ATOMIC_RELAXED);
                        if (v[at] != expect(at, vsalt)) __atomic_add_fetch(mis, 1, __ATOMIC_RELAXED);
                    }
                }];
                [cb commit];
                [flight addObject:cb];
                // references dropped here: the resources live only as long as the command buffer needs them
                while (flight.count > kInFlight) { [flight[0] waitUntilCompleted]; [flight removeObjectAtIndex:0]; }
                rounds++;
            }
            const double elapsed = CACurrentMediaTime() - start;
            if (elapsed >= nextPhase) {
                for (id<MTLCommandBuffer> c in flight) [c waitUntilCompleted];
                [flight removeAllObjects];
                usleep(300000);   // deferred frees and pooled blocks settle
                const long long m = memBytes();
                if (baseline < 0) baseline = m;
                if (m - baseline > maxGrowth) maxGrowth = m - baseline;
                printf("PHASE t=%.0f rounds=%llu buffers=%llu surfaces=%llu failed=%llu mismatched=%llu checks=%llu "
                       "mem=%lld baseline=%lld growth=%lld\n", elapsed, rounds, buffers, surfaces, failed, mismatched, checks,
                       m, baseline, m - baseline);
                nextPhase += phase;
            }
        }
        for (id<MTLCommandBuffer> c in flight) [c waitUntilCompleted];
        [flight removeAllObjects];
        usleep(300000);
        const long long end = memBytes();
        printf("RESULT rounds=%llu buffers=%llu surfaces=%llu failed=%llu mismatched=%llu checks=%llu mem_start=%lld "
               "mem_end=%lld max_phase_growth=%lld seconds=%.1f\n", rounds, buffers, surfaces, failed, mismatched, checks, base0,
               end, maxGrowth, CACurrentMediaTime() - start);
        return failed || mismatched ? 10 : 0;
    }
}
