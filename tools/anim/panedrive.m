// System Settings pane switches for panel-side timing (orch-93): opens panes by URL one after another, `gap_ms` apart,
// and prints on the mach clock when each was asked for and when the front Settings window's title first read that
// pane's title, so a sampler of the panel (tools/iosurf/scansig) can time when the pane reached its final look. The
// expected title of a pane is the one it showed in the first round; later rounds must match it ("title-mismatch"
// otherwise). Without System Settings running, the first open is a cold launch ("cold").
// Needs the Accessibility permission of the app it runs from (Terminal).
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices panedrive.m -o panedrive
// Usage: panedrive <rounds> <gap_ms>
//   prints "win <x> <y> <w> <h>", then per switch "open <round> <pane> <ask_ns> <title_ns> <title> [cold|title-mismatch]"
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

static pid_t settings_pid(void)
{
    for (NSRunningApplication *r in [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.apple.systempreferences"])
        if (!r.terminated) return r.processIdentifier;
    return 0;
}

static NSString *front_title(pid_t pid)
{
    if (!pid) return nil;
    AXUIElementRef app = AXUIElementCreateApplication(pid), win = NULL;
    AXUIElementSetMessagingTimeout(app, 0.5);
    NSString *title = nil;
    if (AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute, (CFTypeRef *)&win) == kAXErrorSuccess && win) {
        CFTypeRef t = NULL;
        if (AXUIElementCopyAttributeValue(win, kAXTitleAttribute, &t) == kAXErrorSuccess && t &&
            CFGetTypeID(t) == CFStringGetTypeID())
            title = (__bridge_transfer NSString *)t;
        else if (t) CFRelease(t);
        CFRelease(win);
    }
    CFRelease(app);
    return title;
}

static BOOL window_bounds(pid_t pid, CGRect *r)
{
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly |
                                                                 kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    for (NSDictionary *w in list)
        if ([w[(id)kCGWindowOwnerPID] intValue] == pid && [w[(id)kCGWindowLayer] intValue] == 0 &&
            CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)w[(id)kCGWindowBounds], r))
            return YES;
    return NO;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 3) { fprintf(stderr, "usage: panedrive rounds gap_ms\n"); return 2; }
        if (!AXIsProcessTrusted()) { printf("stop no Accessibility permission\n"); return 1; }
        const int rounds = atoi(argv[1]);
        const useconds_t gap = (useconds_t)atoi(argv[2]) * 1000;
        NSArray *panes = @[ @"com.apple.Displays-Settings.extension", @"com.apple.Wallpaper-Settings.extension",
                            @"com.apple.Appearance-Settings.extension", @"com.apple.systempreferences.GeneralSettings",
                            @"com.apple.Battery-Settings.extension", @"com.apple.Network-Settings.extension" ];
        NSMutableDictionary *expect = [NSMutableDictionary dictionary];
        BOOL cold = settings_pid() == 0, printedWin = NO;
        for (int r = 0; r < rounds; r++) for (NSString *p in panes) @autoreleasepool {
            NSString *before = front_title(settings_pid()) ?: @"";
            const uint64_t ask = now_ns();
            [[NSWorkspace sharedWorkspace] openURL:[NSURL URLWithString:[@"x-apple.systempreferences:" stringByAppendingString:p]]];
            uint64_t seen = 0;
            NSString *title = nil;
            while (now_ns() - ask < 10000000000ull) {
                NSString *t = front_title(settings_pid());
                if (t.length && ![t isEqualToString:before] && (!expect[p] || [t isEqualToString:expect[p]])) {
                    seen = now_ns(); title = t; break;
                }
                usleep(2000);
            }
            if (!printedWin) {
                CGRect b;
                if (window_bounds(settings_pid(), &b))
                    printf("win %d %d %d %d\n", (int)b.origin.x, (int)b.origin.y, (int)b.size.width, (int)b.size.height);
                printedWin = YES;
            }
            const char *flag = cold ? " cold" : "";
            if (title && !expect[p]) expect[p] = title;
            if (!title) flag = " title-mismatch";
            printf("open %d %s %llu %llu \"%s\"%s\n", r, p.UTF8String, (unsigned long long)ask, (unsigned long long)seen,
                   title.UTF8String ?: "?", flag);
            fflush(stdout);
            cold = NO;
            const uint64_t left = ask + (uint64_t)gap * 1000ull;
            const uint64_t n = now_ns();
            if (left > n) usleep((useconds_t)((left - n) / 1000));
        }
    }
    return 0;
}
