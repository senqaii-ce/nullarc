// B-55 check of the plugin's surface keep cache (nvmtl_surface_keep), on a given NVMTLDriver build loaded in-process
// (nothing installed): its device is made on the NMXAccel accelerator directly, as Metal would.
//  1. A surface wrapped under two keys (BGRA8Unorm and R32Uint) keeps both backings while the application holds the
//     surface, and a new wrapper is a view of the first backing.
//  2. Once the application has let the surface and the wrappers go, the next insert (another surface) drops both
//     entries: both backings are freed. The old "retain count <= 1" test kept them for ever (2 retains, one per backing).
//  3. A live view of a backing whose entry is dropped still reads the surface's contents, and the backing goes with it.
//  4. The plugin wrote its "surface keep:" summary (NVMTL_LOG_PATH is pointed at a file of this run).
// Build: xcrun clang -fobjc-arc -o nvmtltest keepprobe.m -framework Foundation -framework Metal -framework IOSurface -framework IOKit
// (the binary must be called nvmtltest: the plugin admits it by name). Usage: nvmtltest <NVMTLDriver binary>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>
#import <IOKit/IOKitLib.h>
#import <Foundation/Foundation.h>
#include <dlfcn.h>

@interface NSObject (NVMTLDeviceInit)
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static const int W = 256, H = 64;
static int fails;
#define CHECK(c, ...) do { if (c) printf("ok   " __VA_ARGS__); else { printf("FAIL " __VA_ARGS__); fails++; } printf("\n"); } while (0)

static IOSurfaceRef mk(uint32_t v)
{
    IOSurfaceRef s = IOSurfaceCreate((__bridge CFDictionaryRef)@{ (id)kIOSurfaceWidth: @(W), (id)kIOSurfaceHeight: @(H),
        (id)kIOSurfaceBytesPerElement: @4, (id)kIOSurfacePixelFormat: @((uint32_t)'BGRA') });
    IOSurfaceLock(s, 0, NULL);
    for (int y = 0; y < H; y++) { uint32_t *row = (uint32_t *)((uint8_t *)IOSurfaceGetBaseAddress(s) + y * IOSurfaceGetBytesPerRow(s));
        for (int x = 0; x < W; x++) row[x] = v; }
    IOSurfaceUnlock(s, 0, NULL);
    return s;
}

static MTLTextureDescriptor *desc(MTLPixelFormat f)
{
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:f width:W height:H mipmapped:NO];
    d.usage = MTLTextureUsageShaderRead; d.storageMode = MTLStorageModeShared;
    return d;
}

static bool reads(id<MTLDevice> dev, id<MTLCommandQueue> q, id<MTLTexture> t, uint32_t want)
{
  @autoreleasepool {   // the command buffer must not keep the texture past this call
    id<MTLBuffer> out = [dev newBufferWithLength:W * H * 4 options:MTLResourceStorageModeShared];
    memset(out.contents, 0, W * H * 4);
    id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
    [bl copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1)
               toBuffer:out destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
    const uint32_t *o = out.contents;
    if (o[0] != want || o[W * H - 1] != want) { printf("     read 0x%08x/0x%08x, want 0x%08x\n", o[0], o[W * H - 1], want); return false; }
    return true;
  }
}

static void insertOther(id<MTLDevice> dev, IOSurfaceRef o)
{
    @autoreleasepool { id<MTLTexture> t = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:o plane:0]; (void)t; }
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 2) { fprintf(stderr, "usage: nvmtltest <NVMTLDriver binary>\n"); return 2; }
        char logp[256]; snprintf(logp, sizeof logp, "/private/tmp/keepprobe-%d.log", getpid());
        setenv("NVMTL_LOG_PATH", logp, 1);
        if (!dlopen(argv[1], RTLD_NOW | RTLD_LOCAL)) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }
        Class C = NSClassFromString(@"NVMTLDevice");
        io_service_t acc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("NMXAccel"));
        if (!C || !acc) { fprintf(stderr, "no NVMTLDevice class (%p) or NMXAccel (%u)\n", (__bridge void *)C, acc); return 2; }
        id<MTLDevice> dev = (id<MTLDevice>)[[C alloc] initWithAcceleratorPort:acc];
        if (!dev) { fprintf(stderr, "device init failed\n"); return 2; }
        id<MTLCommandQueue> q = [dev newCommandQueue];
        printf("device %s from %s\n", dev.name.UTF8String, argv[1]);

        // 1. two keys, surface held
        IOSurfaceRef s = mk(0xff112233), o1 = mk(0xff000001), o2 = mk(0xff000002);
        __weak id wA, wB;
        @autoreleasepool {
            id<MTLTexture> tA = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:s plane:0];
            id<MTLTexture> tB = [dev newTextureWithDescriptor:desc(MTLPixelFormatR32Uint) iosurface:s plane:0];
            CHECK(tA && tB, "1a two wrappers made (BGRA8Unorm %p, R32Uint %p)", (__bridge void *)tA, (__bridge void *)tB);
            wA = tA; wB = tB;
            CHECK(reads(dev, q, tA, 0xff112233), "1b first wrapper reads the surface");
        }
        printf("     surface retain count with both wrappers gone: %ld\n", (long)CFGetRetainCount(s));
        insertOther(dev, o1);
        CHECK(wA && wB, "1c both backings kept while the application holds the surface (after another insert)");
        @autoreleasepool {
            id<MTLTexture> tA2 = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:s plane:0];
            id parent = nil; @try { parent = [(id)tA2 valueForKey:@"_parent"]; } @catch (id e) { parent = nil; }
            CHECK(tA2 && parent && parent == wA, "1d a new wrapper is a view of the kept backing (parent %p, backing %p)",
                  (__bridge void *)parent, (__bridge void *)wA);
            CHECK(tA2 && reads(dev, q, tA2, 0xff112233), "1e the new wrapper reads the surface");
        }

        // 2. application lets go: the next insert drops both entries
        const long before = (long)CFGetRetainCount(s);
        CFRelease(s); s = NULL;
        printf("     retain count before the application's release: %ld (2 backings + the application)\n", before);
        insertOther(dev, o2);
        CHECK(!wA && !wB, "2  both backings freed at the next insert (A %s, B %s)", wA ? "ALIVE" : "freed", wB ? "ALIVE" : "freed");

        // 3. a live view outlives its dropped entry and reads the surface
        IOSurfaceRef s3 = mk(0xff445566), o3 = mk(0xff000003);
        __weak id w3; id<MTLTexture> v3;
        @autoreleasepool {
            id<MTLTexture> t3 = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:s3 plane:0];
            w3 = t3; v3 = [t3 newTextureViewWithPixelFormat:MTLPixelFormatBGRA8Unorm];
        }
        CFRelease(s3); s3 = NULL;
        insertOther(dev, o3);
        CHECK(v3 && w3, "3a the view keeps its backing after the entry is dropped");
        CHECK(v3 && reads(dev, q, v3, 0xff445566), "3b the live view reads the surface");
        v3 = nil;
        @autoreleasepool { insertOther(dev, o1); }
        CHECK(!w3, "3c the backing goes with the view (the keep no longer holds it)");

        CFRelease(o1); CFRelease(o2); CFRelease(o3);
        NSString *lg = [NSString stringWithContentsOfFile:@(logp) encoding:NSUTF8StringEncoding error:NULL] ?: @"";
        NSRange r = [lg rangeOfString:@"surface keep: "];
        CHECK(r.location != NSNotFound, "4  the plugin logged its keep summary");
        if (r.location != NSNotFound) { NSString *ln = [[lg substringFromIndex:r.location] componentsSeparatedByString:@"\n"][0]; printf("     %s\n", ln.UTF8String); }
        unlink(logp);
        printf("%s: %d failure(s)\n", fails ? "FAILED" : "PASSED", fails);
        return fails ? 1 : 0;
    }
}
