// Offscreen IOSurface upload -> fragment sampling -> IOSurface readback.
// Build as mtlprobe (the existing test-only allow list), link Foundation/Metal/IOSurface.
// Usage: mtlprobe [seconds, 1..1800] [row bytes: 1152 copy fallback, 1280 direct host]
// CPU changes both pixel content and IOSurface seed each frame; every output pixel is checked.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

static const NSUInteger W = 257, H = 193;
static double now(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1e9; }
static uint32_t pixel(NSUInteger x, NSUInteger y, unsigned frame) {
    return 0xff000000u | ((uint32_t)(x * 31 + y * 131 + frame * 7919) & 0x00ffffffu);
}
static int guards(void) {
    const char *names[] = {"phx_dma_unsafe", "phx_tlb_timeouts", "phx_mem_quarantined",
        "phx_vm_faults", "phx_ktext_hits", "phx_hang_kills", "nvaccelfb", "nvaccel_iop"};
    for (unsigned i = 0; i < sizeof(names)/sizeof(names[0]); i++) {
        char key[96]; snprintf(key, sizeof key, "debug.%s", names[i]);
        int value = -1; size_t n = sizeof value;
        if (sysctlbyname(key, &value, &n, NULL, 0) || value != 0) {
            fprintf(stderr, "FAIL guard %s=%d\n", key, value); return 0;
        }
    }
    int headless = 0; size_t n = sizeof headless;
    return !sysctlbyname("debug.nmxaccel_headless", &headless, &n, NULL, 0) && headless == 1;
}
static IOSurfaceRef makeSurface(NSUInteger row) {
    NSDictionary *props = @{(__bridge NSString *)kIOSurfaceWidth: @(W),
        (__bridge NSString *)kIOSurfaceHeight: @(H),
        (__bridge NSString *)kIOSurfaceBytesPerElement: @4,
        (__bridge NSString *)kIOSurfaceBytesPerRow: @(row),
        (__bridge NSString *)kIOSurfaceAllocSize: @(row * H),
        (__bridge NSString *)kIOSurfacePixelFormat: @(0x42475241u)};
    return IOSurfaceCreate((__bridge CFDictionaryRef)props);
}
static NSString *const shader = @"#include <metal_stdlib>\n"
    "using namespace metal;\n"
    "struct V { float4 pos [[position]]; };\n"
    "vertex V vs(uint id [[vertex_id]]) {\n"
    " const float2 p[3] = {float2(-1,-1),float2(3,-1),float2(-1,3)};\n"
    " V v; v.pos=float4(p[id],0,1); return v; }\n"
    "fragment float4 fs(V v [[stage_in]], texture2d<float, access::read> t [[texture(0)]]) {\n"
    " return t.read(uint2(v.pos.xy)); }\n";

int main(int argc, char **argv) {
    const double seconds = argc > 1 ? atof(argv[1]) : 10;
    const NSUInteger row = argc > 2 ? strtoul(argv[2], NULL, 10) : 1152;
    if (!(seconds >= 1 && seconds <= 1800) || (row != 1152 && row != 1280)) return 2;
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (!guards()) { fprintf(stderr, "headless safety preflight failed\n"); return 3; }
    @autoreleasepool {
        id<MTLDevice> dev = nil;
        for (id<MTLDevice> candidate in MTLCopyAllDevices())
            if ([NSStringFromClass(candidate.class) hasPrefix:@"NVMTL"]) { dev = candidate; break; }
        if (!dev) { fprintf(stderr, "no NVMTL GPU\n"); return 4; }
        NSError *error = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:shader options:nil error:&error];
        if (!lib) { fprintf(stderr, "library: %s\n", error.description.UTF8String); return 5; }
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = [lib newFunctionWithName:@"vs"];
        pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
        id<MTLRenderPipelineState> ps = [dev newRenderPipelineStateWithDescriptor:pd error:&error];
        if (!ps) { fprintf(stderr, "pipeline: %s\n", error.description.UTF8String); return 6; }
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        IOSurfaceRef input = makeSurface(row), output = makeSurface(row);
        if (!input || !output || IOSurfaceGetBytesPerRow(input) != row || IOSurfaceGetBytesPerRow(output) != row) {
            fprintf(stderr, "surface allocation/layout failed\n"); return 7;
        }
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:W height:H mipmapped:NO];
        td.storageMode = MTLStorageModeShared; td.usage = MTLTextureUsageShaderRead;
        id<MTLTexture> source = [dev newTextureWithDescriptor:td iosurface:input plane:0];
        td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        id<MTLTexture> target = [dev newTextureWithDescriptor:td iosurface:output plane:0];
        if (!source || !target || !queue) { fprintf(stderr, "texture/queue creation failed\n"); return 8; }
        printf("START pid=%d device=%s width=%lu height=%lu row=%lu seconds=%.1f\n", getpid(), dev.name.UTF8String,
               (unsigned long)W, (unsigned long)H, (unsigned long)row, seconds);
        const double start = now(); double nextLog = start, maxFrame = 0; unsigned frames = 0;
        do {
            @autoreleasepool {
                const double begin = now();
                if (!guards()) return 9;
                if (IOSurfaceLock(input, 0, NULL)) return 10;
                uint8_t *base = IOSurfaceGetBaseAddress(input);
                for (NSUInteger y=0; y<H; y++) for (NSUInteger x=0; x<W; x++)
                    ((uint32_t *)(base+y*row))[x] = pixel(x,y,frames);
                if (IOSurfaceUnlock(input, 0, NULL)) return 11;
                id<MTLCommandBuffer> cb = [queue commandBuffer];
                MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
                rp.colorAttachments[0].texture = target;
                rp.colorAttachments[0].loadAction = MTLLoadActionClear;
                rp.colorAttachments[0].clearColor = MTLClearColorMake(0,0,0,1);
                rp.colorAttachments[0].storeAction = MTLStoreActionStore;
                id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
                if (!cb || !enc) return 12;
                [enc setRenderPipelineState:ps];
                [enc setFragmentTexture:source atIndex:0];
                [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
                [enc endEncoding]; [cb commit]; [cb waitUntilCompleted];
                if (cb.status != MTLCommandBufferStatusCompleted || cb.error) {
                    fprintf(stderr, "FAIL completion frame=%u status=%ld error=%s\n", frames, (long)cb.status, cb.error.description.UTF8String); return 13;
                }
                if (IOSurfaceLock(output, kIOSurfaceLockReadOnly, NULL)) return 14;
                const uint8_t *pixels = IOSurfaceGetBaseAddress(output);
                NSUInteger bad = 0; uint32_t got = 0, want = 0; NSUInteger bx=0, by=0;
                for (NSUInteger y=0; y<H; y++) for (NSUInteger x=0; x<W; x++) {
                    uint32_t value = ((const uint32_t *)(pixels+y*row))[x], expected = pixel(x,y,frames);
                    if (value != expected) { if (!bad) {got=value;want=expected;bx=x;by=y;} bad++; }
                }
                if (IOSurfaceUnlock(output, kIOSurfaceLockReadOnly, NULL)) return 15;
                if (bad) {
                    fprintf(stderr, "FAIL pixels frame=%u bad=%lu first=%lu,%lu got=%08x expected=%08x\n", frames,
                            (unsigned long)bad,(unsigned long)bx,(unsigned long)by,got,want); return 16;
                }
                frames++; double elapsed = now()-begin; if (elapsed > maxFrame) maxFrame=elapsed;
                if (now() >= nextLog) {
                    printf("PROGRESS frames=%u elapsed=%.3f max_frame_ms=%.3f input_seed=%u\n", frames,now()-start,maxFrame*1000,IOSurfaceGetSeed(input));
                    nextLog=now()+1;
                }
            }
            usleep(20000);
        } while (now()-start < seconds);
        if (!guards()) return 17;
        printf("PASS frames=%u pixels=%llu elapsed=%.3f max_frame_ms=%.3f row=%lu\n",frames,
               (unsigned long long)frames*W*H,now()-start,maxFrame*1000,(unsigned long)row);
        source=nil;target=nil;CFRelease(input);CFRelease(output);
    }
    return 0;
}
