// A compositor's graphics-pipeline load without a display (RX16 freeze hunt, 2026-11-15): every frame one render pass
// into a 2560x1600 IOSurface-backed BGRA target draws QUADS textured, alpha-blended quads sampled from WINDOWS
// IOSurface-backed "window" textures, whose contents the CPU rewrites a few rows of each frame (as apps redraw).
// Paced at 60 frames a second. Every 120th frame the target is read back and a background pixel and a pixel under
// the topmost opaque quad are checked. Build as `mtlprobe` (the built-in test allowlist):
//   clang -fobjc-arc -framework Foundation -framework Metal -framework IOSurface -framework QuartzCore compositeload.m -o mtlprobe
// Usage: mtlprobe SECONDS [QUADS] [WINDOWS]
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
    "struct Quad { float4 rect; float4 tint; uint tex; };\n"
    "struct V { float4 pos [[position]]; float2 uv; float4 tint; uint tex [[flat]]; };\n"
    "vertex V vs(uint vid [[vertex_id]], uint iid [[instance_id]], constant Quad *q [[buffer(0)]]) {\n"
    "  const float2 c[6] = {float2(0,0),float2(1,0),float2(0,1),float2(1,0),float2(1,1),float2(0,1)};\n"
    "  Quad d = q[iid]; float2 p = d.rect.xy + c[vid] * d.rect.zw; V o;\n"
    "  o.pos = float4(p * 2.0 - 1.0, 0, 1); o.pos.y = -o.pos.y; o.uv = c[vid]; o.tint = d.tint; o.tex = d.tex; return o; }\n"
    "fragment float4 fs(V in [[stage_in]], array<texture2d<float>, 8> t [[texture(0)]], sampler s [[sampler(0)]]) {\n"
    "  float4 c = t[in.tex].sample(s, in.uv); return float4(c.rgb * in.tint.rgb, in.tint.a); }\n";

typedef struct { float rect[4]; float tint[4]; uint32_t tex, pad[3]; } Quad;

static uint32_t rnd(uint64_t *s) { *s = *s * 6364136223846793005ull + 1442695040888963407ull; return (uint32_t)(*s >> 33); }
static long long memBytes(void) { long long v = -1; size_t n = sizeof v; return sysctlbyname("debug.phx_mem_bytes", &v, &n, NULL, 0) ? -1 : v; }

static IOSurfaceRef surface(int w, int h) {
    return IOSurfaceCreate((__bridge CFDictionaryRef)@{(id)kIOSurfaceWidth: @(w), (id)kIOSurfaceHeight: @(h),
        (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfacePixelFormat: @((uint32_t)'BGRA')});
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc < 2 || argc > 4) return 64;
    const double seconds = atof(argv[1]);
    const unsigned quads = argc >= 3 ? (unsigned)atoi(argv[2]) : 300, windows = argc >= 4 ? (unsigned)atoi(argv[3]) : 8;
    if (!(seconds > 0 && seconds <= 7200) || quads < 2 || quads > 4096 || windows < 1 || windows > 8) return 64;
    const int W = 2560, H = 1600, TW = 800, TH = 600;
    uint64_t seed = 99;
    @autoreleasepool {
        id<MTLDevice> dev = nil;
        for (id<MTLDevice> candidate in MTLCopyAllDevices())
            if ([NSStringFromClass(candidate.class) hasPrefix:@"NVMTL"]) dev = candidate;
        if (!dev) { fprintf(stderr, "NVMTL device unavailable\n"); return 1; }
        NSError *error = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:source options:nil error:&error];
        if (!lib) { fprintf(stderr, "library: %s\n", error.description.UTF8String); return 2; }
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = [lib newFunctionWithName:@"vs"];
        pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
        pd.colorAttachments[0].blendingEnabled = YES;
        pd.colorAttachments[0].sourceRGBBlendFactor = MTLBlendFactorSourceAlpha;
        pd.colorAttachments[0].destinationRGBBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
        pd.colorAttachments[0].sourceAlphaBlendFactor = MTLBlendFactorOne;
        pd.colorAttachments[0].destinationAlphaBlendFactor = MTLBlendFactorOneMinusSourceAlpha;
        id<MTLRenderPipelineState> pipe = [dev newRenderPipelineStateWithDescriptor:pd error:&error];
        if (!pipe) { fprintf(stderr, "pipeline: %s\n", error.description.UTF8String); return 2; }
        MTLSamplerDescriptor *sd = [MTLSamplerDescriptor new];
        sd.minFilter = sd.magFilter = MTLSamplerMinMagFilterLinear;
        id<MTLSamplerState> sampler = [dev newSamplerStateWithDescriptor:sd];
        // the "framebuffer" and the "windows": IOSurface-backed, as WindowServer's are
        IOSurfaceRef fbs = surface(W, H);
        MTLTextureDescriptor *fd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:W height:H mipmapped:NO];
        fd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        fd.storageMode = MTLStorageModeShared;
        id<MTLTexture> fb = fbs ? [dev newTextureWithDescriptor:fd iosurface:fbs plane:0] : nil;
        NSMutableArray<id<MTLTexture>> *wins = [NSMutableArray new];
        IOSurfaceRef ws[8] = {0};
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:TW height:TH mipmapped:NO];
        td.usage = MTLTextureUsageShaderRead;
        td.storageMode = MTLStorageModeShared;
        for (unsigned i = 0; i < windows; i++) {
            ws[i] = surface(TW, TH);
            id<MTLTexture> t = ws[i] ? [dev newTextureWithDescriptor:td iosurface:ws[i] plane:0] : nil;
            if (!t) { fprintf(stderr, "window texture %u\n", i); return 3; }
            IOSurfaceLock(ws[i], 0, NULL);
            uint32_t *p = IOSurfaceGetBaseAddress(ws[i]);
            const size_t rb = IOSurfaceGetBytesPerRow(ws[i]) / 4;
            for (int y = 0; y < TH; y++) for (int x = 0; x < TW; x++) p[y * rb + x] = 0xff000000u | (i * 0x1f3f5f) | (x ^ y);
            IOSurfaceUnlock(ws[i], 0, NULL);
            [wins addObject:t];
        }
        if (!fb) { fprintf(stderr, "framebuffer texture\n"); return 3; }
        id<MTLBuffer> qb = [dev newBufferWithLength:sizeof(Quad) * quads options:MTLResourceStorageModeShared];
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        const double start = CACurrentMediaTime();
        printf("START pid=%d target=%dx%d quads=%u windows=%u seconds=%.0f mem=%lld\n", getpid(), W, H, quads, windows, seconds, memBytes());
        uint64_t frames = 0, failed = 0, mismatched = 0, checks = 0;
        double maxMs = 0, nextReport = 10;
        for (uint32_t n = 1; CACurrentMediaTime() - start < seconds; n++) {
            const double t0 = CACurrentMediaTime();
            // apps redraw: rewrite a band of rows in two windows
            for (unsigned k = 0; k < 2; k++) {
                const unsigned i = rnd(&seed) % windows;
                IOSurfaceLock(ws[i], 0, NULL);
                uint32_t *p = IOSurfaceGetBaseAddress(ws[i]);
                const size_t rb = IOSurfaceGetBytesPerRow(ws[i]) / 4;
                const int y0 = (int)(rnd(&seed) % (TH - 40));
                for (int y = y0; y < y0 + 40; y++) for (int x = 0; x < TW; x++) p[y * rb + x] = 0xff000000u | (n * 2654435761u ^ x ^ y);
                IOSurfaceUnlock(ws[i], 0, NULL);
            }
            // quads: random rects; the last one is opaque white over a known spot (checked below)
            Quad *q = qb.contents;
            for (unsigned i = 0; i < quads; i++) {
                const float w = 0.05f + (rnd(&seed) % 300) / 1000.0f, h = 0.05f + (rnd(&seed) % 300) / 1000.0f;
                q[i] = (Quad){{(rnd(&seed) % 1000) / 1000.0f * (1 - w), (rnd(&seed) % 1000) / 1000.0f * (1 - h), w, h},
                              {(rnd(&seed) % 100) / 100.0f, (rnd(&seed) % 100) / 100.0f, (rnd(&seed) % 100) / 100.0f, 0.4f + (rnd(&seed) % 60) / 100.0f},
                              rnd(&seed) % windows, {0, 0, 0}};
            }
            q[quads - 1] = (Quad){{0.40f, 0.40f, 0.10f, 0.10f}, {1, 1, 1, 1}, 0, {0, 0, 0}};
            MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
            rp.colorAttachments[0].texture = fb;
            rp.colorAttachments[0].loadAction = MTLLoadActionClear;
            rp.colorAttachments[0].clearColor = MTLClearColorMake(0.0, 0.25, 0.5, 1.0);
            rp.colorAttachments[0].storeAction = MTLStoreActionStore;
            id<MTLCommandBuffer> cb = [queue commandBuffer];
            id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:rp];
            [e setRenderPipelineState:pipe];
            [e setVertexBuffer:qb offset:0 atIndex:0];
            id<MTLTexture> bound[8];
            for (unsigned i = 0; i < 8; i++) bound[i] = wins[i % windows];
            [e setFragmentTextures:bound withRange:NSMakeRange(0, 8)];
            [e setFragmentSamplerState:sampler atIndex:0];
            [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6 instanceCount:quads];
            [e endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            frames++;
            const double ms = (CACurrentMediaTime() - t0) * 1000;
            if (ms > maxMs) maxMs = ms;
            if (cb.status != MTLCommandBufferStatusCompleted || cb.error) {
                if (++failed <= 5) fprintf(stderr, "FRAME %u status=%ld error=%s\n", n, (long)cb.status, cb.error ? cb.error.description.UTF8String : "none");
            } else if (n % 120 == 0) {
                // the corner (0,0) is under random quads; the centre of the last (opaque white) quad is known
                uint32_t centre = 0;
                [fb getBytes:&centre bytesPerRow:4 fromRegion:MTLRegionMake2D((NSUInteger)(W * 0.45), (NSUInteger)(H * 0.45), 1, 1) mipmapLevel:0];
                checks++;
                // white window content times white tint: the sampled texel itself, opaque (alpha 1)
                if ((centre >> 24) != 0xff) { if (++mismatched <= 5) fprintf(stderr, "MISMATCH frame %u centre 0x%08x\n", n, centre); }
            }
            const double el = CACurrentMediaTime() - start;
            if (el >= nextReport) {
                printf("PROGRESS t=%.0f frames=%llu failed=%llu mismatched=%llu checks=%llu max_frame_ms=%.3f mem=%lld\n", el, frames,
                       failed, mismatched, checks, maxMs, memBytes());
                nextReport += 10;
            }
            const double wait = 1.0 / 60 - (CACurrentMediaTime() - t0);
            if (wait > 0) usleep((useconds_t)(wait * 1e6));
        }
        printf("RESULT frames=%llu failed=%llu mismatched=%llu checks=%llu max_frame_ms=%.3f seconds=%.1f mem=%lld\n", frames, failed,
               mismatched, checks, maxMs, CACurrentMediaTime() - start, memBytes());
        for (unsigned i = 0; i < windows; i++) if (ws[i]) CFRelease(ws[i]);
        if (fbs) CFRelease(fbs);
        return failed || mismatched ? 10 : 0;
    }
}
