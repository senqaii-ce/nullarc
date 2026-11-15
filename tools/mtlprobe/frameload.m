// A desktop-like GPU load for headless experiments (RX16 freeze hunt, 2026-11-15): every frame a compute pass
// writes a full 2560x1600 BGRA frame into a GPU buffer, then a blit copies it into a CPU-visible buffer, as a
// compositor renders and the display pipe copies. Paced at 60 frames a second; a few sampled pixels are checked.
// Build as `mtlprobe` (the built-in test allowlist):
//   clang -fobjc-arc -framework Foundation -framework Metal -framework QuartzCore frameload.m -o mtlprobe
// Usage: mtlprobe SECONDS [WIDTH HEIGHT]   (SECONDS <= 7200)
// Prints PROGRESS every 10 s and RESULT at the end; exit 0 only if every frame completed without error and every
// check matched.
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
    "kernel void paint(device uint *frame [[buffer(0)]], constant uint2 &params [[buffer(1)]],\n"
    "                  uint id [[thread_position_in_grid]]) {\n"
    "  if (id >= params.x) return;\n"
    "  uint v = id * 2654435761u ^ params.y * 40503u;\n"
    "  frame[id] = (v ^ (v >> 13)) | 0xff000000u;\n"
    "}\n";

static uint32_t expected(uint32_t id, uint32_t frameNo) {
    uint32_t v = id * 2654435761u ^ frameNo * 40503u;
    return (v ^ (v >> 13)) | 0xff000000u;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc != 2 && argc != 4) return 64;
    const double seconds = atof(argv[1]);
    const uint32_t width = argc == 4 ? (uint32_t)atoi(argv[2]) : 2560, height = argc == 4 ? (uint32_t)atoi(argv[3]) : 1600;
    if (!(seconds > 0 && seconds <= 7200) || width < 16 || width > 8192 || height < 16 || height > 8192) return 64;
    const uint32_t pixels = width * height;
    const size_t bytes = (size_t)pixels * 4;
    @autoreleasepool {
        id<MTLDevice> dev = nil;
        for (id<MTLDevice> candidate in MTLCopyAllDevices())
            if ([NSStringFromClass(candidate.class) hasPrefix:@"NVMTL"]) dev = candidate;
        if (!dev) { fprintf(stderr, "NVMTL device unavailable\n"); return 1; }
        NSError *error = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:source options:nil error:&error];
        id<MTLComputePipelineState> pipeline = lib ?
            [dev newComputePipelineStateWithFunction:[lib newFunctionWithName:@"paint"] error:&error] : nil;
        if (!pipeline) { fprintf(stderr, "pipeline: %s\n", error.description.UTF8String); return 2; }
        id<MTLBuffer> frame = [dev newBufferWithLength:bytes options:MTLResourceStorageModePrivate];
        id<MTLBuffer> copy = [dev newBufferWithLength:bytes options:MTLResourceStorageModeShared];
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        if (!frame || !copy || !copy.contents || !queue) { fprintf(stderr, "buffers\n"); return 3; }
        const NSUInteger group = pipeline.maxTotalThreadsPerThreadgroup < 256 ? pipeline.maxTotalThreadsPerThreadgroup : 256;
        const double start = CACurrentMediaTime();
        printf("START pid=%d frame=%ux%u bytes=%zu seconds=%.0f\n", getpid(), width, height, bytes, seconds);
        uint64_t frames = 0, failed = 0, mismatched = 0, checks = 0;
        double maxFrameMs = 0, nextReport = 10;
        for (uint32_t n = 1;; n++) {
            const double t0 = CACurrentMediaTime();
            if (t0 - start >= seconds) break;
            const uint32_t params[2] = {pixels, n};
            id<MTLCommandBuffer> cb = [queue commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
            [enc setComputePipelineState:pipeline];
            [enc setBuffer:frame offset:0 atIndex:0];
            [enc setBytes:params length:sizeof(params) atIndex:1];
            [enc dispatchThreadgroups:MTLSizeMake((pixels + group - 1) / group, 1, 1)
                threadsPerThreadgroup:MTLSizeMake(group, 1, 1)];
            [enc endEncoding];
            id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
            [blit copyFromBuffer:frame sourceOffset:0 toBuffer:copy destinationOffset:0 size:bytes];
            [blit endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            frames++;
            const double ms = (CACurrentMediaTime() - t0) * 1000;
            if (ms > maxFrameMs) maxFrameMs = ms;
            if (cb.status != MTLCommandBufferStatusCompleted || cb.error) {
                failed++;
                if (failed <= 5)
                    fprintf(stderr, "FRAME %u status=%ld error=%s\n", n, (long)cb.status,
                            cb.error ? cb.error.description.UTF8String : "none");
            } else if (n % 60 == 0) {
                const uint32_t *px = (const uint32_t *)copy.contents;
                for (uint32_t k = 0; k < 64; k++) {
                    const uint32_t id = (uint32_t)(((uint64_t)k * 2654435761u + n) % pixels);
                    checks++;
                    if (px[id] != expected(id, n) && ++mismatched <= 5)
                        fprintf(stderr, "MISMATCH frame %u pixel %u: 0x%08x want 0x%08x\n", n, id, px[id], expected(id, n));
                }
            }
            const double elapsed = CACurrentMediaTime() - start;
            if (elapsed >= nextReport) {
                printf("PROGRESS t=%.0f frames=%llu failed=%llu mismatched=%llu checks=%llu max_frame_ms=%.3f\n", elapsed,
                       frames, failed, mismatched, checks, maxFrameMs);
                nextReport += 10;
            }
            const double wait = 1.0 / 60 - (CACurrentMediaTime() - t0);
            if (wait > 0) usleep((useconds_t)(wait * 1e6));
        }
        printf("RESULT frames=%llu failed=%llu mismatched=%llu checks=%llu max_frame_ms=%.3f seconds=%.1f\n", frames, failed,
               mismatched, checks, maxFrameMs, CACurrentMediaTime() - start);
        return failed || mismatched ? 10 : 0;
    }
}
