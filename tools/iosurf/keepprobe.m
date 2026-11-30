// RX16 B-55 check of the plugin's surface keep cache (nvmtl_surface_keep), on a given NVMTLDriver build loaded in-process
// (nothing installed): its device is made on the NMXAccel accelerator directly, as Metal would.
//  1. A surface wrapped under two keys (BGRA8Unorm and R32Uint) keeps both backings while the application holds the
//     surface, and successive wrappers reuse their corresponding backings.
//  2. Once the application has let the surface and the wrappers go, the next insert (another surface) drops both
//     entries: both backings are freed. The old "retain count <= 1" test kept them for ever (2 retains, one per backing).
//  3. A live view of a backing whose entry is dropped still reads the surface's contents, and the backing goes with it.
// Build: xcrun clang -fobjc-arc -o nvmtltest keepprobe.m -framework Foundation -framework Metal -framework IOSurface -framework IOKit
// (the binary must be called nvmtltest: the plugin admits it by name). Usage: nvmtltest <NVMTLDriver binary>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>
#import <IOKit/IOKitLib.h>
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <stdlib.h>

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
    if (!s || IOSurfaceLock(s, 0, NULL) != kIOReturnSuccess) {
        fprintf(stderr, "could not allocate or lock the test IOSurface\n");
        exit(2);
    }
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
    if (!out || !out.contents) return false;
    memset(out.contents, 0, W * H * 4);
    id<MTLCommandBuffer> cb = [q commandBuffer]; id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
    if (!cb || !bl) return false;
    [bl copyFromTexture:t sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(W, H, 1)
               toBuffer:out destinationOffset:0 destinationBytesPerRow:W * 4 destinationBytesPerImage:W * H * 4];
    [bl endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) return false;
    const uint32_t *o = out.contents;
    if (o[0] != want || o[W * H - 1] != want) { printf("     read 0x%08x/0x%08x, want 0x%08x\n", o[0], o[W * H - 1], want); return false; }
    return true;
  }
}

static bool insertOther(id<MTLDevice> dev, IOSurfaceRef o)
{
    @autoreleasepool {
        return [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:o plane:0] != nil;
    }
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 2) { fprintf(stderr, "usage: nvmtltest <NVMTLDriver binary>\n"); return 2; }
        // Exercise the private backing path with both comparison plugins.
        if (setenv("NVMTL_NO_SURFACE_HOST", "1", 1) || setenv("NVMTL_NO_SURFACE_SHARE", "1", 1)) {
            perror("setenv");
            return 2;
        }
        if (NSClassFromString(@"NVMTLDevice")) {
            fprintf(stderr, "plugin class already loaded; refusing ambiguous test\n");
            return 2;
        }
        if (!dlopen(argv[1], RTLD_NOW | RTLD_LOCAL)) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }
        Class C = NSClassFromString(@"NVMTLDevice");
        io_service_t acc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("NMXAccel"));
        if (!C || !acc) { if (acc) IOObjectRelease(acc); fprintf(stderr, "no NVMTLDevice class (%p) or NMXAccel (%u)\n", (__bridge void *)C, acc); return 2; }
        id<MTLDevice> dev = (id<MTLDevice>)[[C alloc] initWithAcceleratorPort:acc];
        IOObjectRelease(acc);
        if (!dev) { fprintf(stderr, "device init failed\n"); return 2; }
        id<MTLCommandQueue> q = [dev newCommandQueue];
        if (!q) { fprintf(stderr, "command queue init failed\n"); return 2; }
        printf("device %s from %s\n", dev.name.UTF8String, argv[1]);

        // 1. two keys, surface held
        IOSurfaceRef s = mk(0xff112233), o1 = mk(0xff000001), o2 = mk(0xff000002);
        __weak id wA, wB;
        @autoreleasepool {
            id<MTLTexture> tA = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:s plane:0];
            id<MTLTexture> tB = [dev newTextureWithDescriptor:desc(MTLPixelFormatR32Uint) iosurface:s plane:0];
            CHECK(tA && tB, "1a two wrappers made (BGRA8Unorm %p, R32Uint %p)", (__bridge void *)tA, (__bridge void *)tB);
            wA = tA; wB = tB;
            CHECK(tA && reads(dev, q, tA, 0xff112233), "1b first wrapper reads the surface");
        }
        printf("     surface retain count with both wrappers gone: %ld\n", (long)CFGetRetainCount(s));
        CHECK(insertOther(dev, o1), "insert a separate IOSurface before checking backing lifetime");
        CHECK(wA && wB, "1c both backings kept while the application holds the surface (after another insert)");
        @autoreleasepool {
            MTLPixelFormat formats[] = {MTLPixelFormatBGRA8Unorm, MTLPixelFormatR32Uint};
            for (unsigned i = 0; i < 2; i++) {
                id<MTLTexture> texture = [dev newTextureWithDescriptor:desc(formats[i]) iosurface:s plane:0];
                id backing = i == 0 ? wA : wB;
                id parent = nil;
                @try { parent = [(id)texture valueForKey:@"_parent"]; } @catch (id e) { parent = nil; }
                CHECK(texture && parent && parent == backing, "1d format %lu reuses its kept backing", (unsigned long)formats[i]);
                CHECK(texture && reads(dev, q, texture, 0xff112233), "1e format %lu reads the surface", (unsigned long)formats[i]);
            }
        }

        // 2. application lets go: the next insert drops both entries
        const long before = (long)CFGetRetainCount(s);
        CFRelease(s); s = NULL;
        printf("     retain count before the application's release: %ld (2 backings + the application)\n", before);
        CHECK(insertOther(dev, o2), "insert a separate IOSurface before checking backing lifetime");
        CHECK(!wA && !wB, "2  both backings freed at the next insert (A %s, B %s)", wA ? "ALIVE" : "freed", wB ? "ALIVE" : "freed");

        // 3. a live view outlives its dropped entry and reads the surface
        IOSurfaceRef s3 = mk(0xff445566), o3 = mk(0xff000003);
        __weak id w3; id<MTLTexture> v3;
        @autoreleasepool {
            id<MTLTexture> t3 = [dev newTextureWithDescriptor:desc(MTLPixelFormatBGRA8Unorm) iosurface:s3 plane:0];
            w3 = t3; v3 = [t3 newTextureViewWithPixelFormat:MTLPixelFormatBGRA8Unorm];
        }
        CFRelease(s3); s3 = NULL;
        CHECK(insertOther(dev, o3), "insert a separate IOSurface before checking backing lifetime");
        @autoreleasepool {
            CHECK(v3 && w3, "3a the view keeps its backing after the entry is dropped");
        }
        CHECK(v3 && reads(dev, q, v3, 0xff445566), "3b the live view reads the surface");
        v3 = nil;
        CHECK(!w3, "3c the backing goes with the view (the keep no longer holds it)");

        CFRelease(o1); CFRelease(o2); CFRelease(o3);
        printf("%s: %d failure(s)\n", fails ? "FAILED" : "PASSED", fails);
        return fails ? 1 : 0;
    }
}
