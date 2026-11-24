// Covers the whole panel with one opaque window for a while, so every other window is fully occluded (orch-94: does a
// lagging app's CoreAnimation load follow WindowServer compositing it?). Prints the mach clock when the cover is on
// screen and when it goes. Esc or any click ends it early.
// Build: clang -fobjc-arc -framework Cocoa cover.m -o cover
// Usage: cover <seconds>     prints "on <mach_ns>" and "off <mach_ns>"
#import <Cocoa/Cocoa.h>
#include <mach/mach_time.h>

static uint64_t now_ns(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom;
}

@interface CoverWindow : NSWindow
@end
@implementation CoverWindow
- (BOOL)canBecomeKeyWindow { return YES; }
- (void)keyDown:(NSEvent *)e { if (e.keyCode == 53) [NSApp terminate:nil]; }
- (void)mouseDown:(NSEvent *)e { [NSApp terminate:nil]; }
@end

int main(int argc, char **argv)
{
    @autoreleasepool {
        const double secs = argc > 1 ? atof(argv[1]) : 10;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        NSRect fr = NSScreen.mainScreen.frame;
        CoverWindow *w = [[CoverWindow alloc] initWithContentRect:fr styleMask:NSWindowStyleMaskBorderless
                                                          backing:NSBackingStoreBuffered defer:NO];
        w.opaque = YES;
        w.backgroundColor = NSColor.blackColor;
        w.level = NSFloatingWindowLevel;
        NSTextField *t = [NSTextField labelWithString:@"ölçüm sürüyor: dokunmayın (measurement running)"];
        t.textColor = NSColor.grayColor;
        t.font = [NSFont systemFontOfSize:28];
        [t sizeToFit];
        [t setFrameOrigin:NSMakePoint((fr.size.width - t.frame.size.width) / 2, fr.size.height / 2)];
        [w.contentView addSubview:t];
        [w makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.2 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            printf("on %llu\n", (unsigned long long)now_ns());
            fflush(stdout);
        });
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(secs * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [NSApp terminate:nil];
        });
        [NSApp run];
    }
    return 0;
}
