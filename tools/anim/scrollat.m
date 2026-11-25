// Scrolls a window the way a trackpad would (orch-100: Finder, the Apps view): moves the pointer to a point, then posts
// pixel scroll-wheel events there at a fixed rate, each only while the topmost window at that point belongs to `pid`
// (its own windows at any layer, so Spotlight's panel counts; other apps' only at layer 0), and stops otherwise. Prints "scroll <i> <mach_ns>" per event.
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices scrollat.m -o scrollat
// Usage: scrollat <pid> <x> <y> <events> <pixels_per_event> <interval_ms>   (negative pixels scroll the content up)
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <unistd.h>

static uint64_t now_ns(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom;
}

// ordinary windows (layer 0) and the target's own windows at any layer; the Dock's full-screen layer-20 overlay and the
// cursor do not take scroll events away from the window under them
static pid_t top_owner_at(CGPoint p, pid_t pid)
{
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly |
                                                                 kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    for (NSDictionary *w in list) {
        CGRect r;
        const int layer = [w[(id)kCGWindowLayer] intValue], owner = [w[(id)kCGWindowOwnerPID] intValue];
        if ([w[(id)kCGWindowAlpha] doubleValue] <= 0 || (layer != 0 && owner != pid)) continue;
        if (CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)w[(id)kCGWindowBounds], &r) && CGRectContainsPoint(r, p))
            return [w[(id)kCGWindowOwnerPID] intValue];
    }
    return 0;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 7) { fprintf(stderr, "usage: scrollat pid x y events pixels interval_ms\n"); return 2; }
        const pid_t pid = atoi(argv[1]);
        const CGPoint p = CGPointMake(atof(argv[2]), atof(argv[3]));
        const int n = atoi(argv[4]), px = atoi(argv[5]);
        const useconds_t gap = (useconds_t)atoi(argv[6]) * 1000;
        if (!AXIsProcessTrusted()) { printf("stop no Accessibility permission\n"); return 1; }
        CGEventRef mv = CGEventCreateMouseEvent(NULL, kCGEventMouseMoved, p, kCGMouseButtonLeft);
        CGEventPost(kCGHIDEventTap, mv);
        CFRelease(mv);
        usleep(150000);
        for (int i = 0; i < n; i++) {
            const pid_t o = top_owner_at(p, pid);
            if (o != pid) { printf("stop the window at the point belongs to pid %d at event %d\n", (int)o, i); return 1; }
            CGEventRef e = CGEventCreateScrollWheelEvent(NULL, kCGScrollEventUnitPixel, 1, px);
            CGEventSetLocation(e, p);
            const uint64_t t = now_ns();
            CGEventPost(kCGHIDEventTap, e);
            CFRelease(e);
            printf("scroll %d %llu\n", i, (unsigned long long)t);
            fflush(stdout);
            usleep(gap);
        }
    }
    return 0;
}
