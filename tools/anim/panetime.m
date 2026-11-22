// Times System Settings pane switches (RX16 latency, the orchestrator's priority after 60 Hz): opens panes by URL, one
// after another, and polls Accessibility until (1) the front System Settings window's title changes to the new pane and
// (2) the window's content settles (the number of Accessibility elements under it stops changing for three walks in a
// row). Prints, per switch, the milliseconds to the title and to settled content, and the walk count. The first switch
// of a run with System Settings not running is a cold launch. Content "settled" means laid out, not necessarily drawn;
// the display-pipe counters show what reached the panel. Needs the Accessibility permission of the app it runs from.
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices panetime.m -o panetime
// Usage: panetime [rounds]   (default 3 rounds over the pane list; System Settings is left open at the end)
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <unistd.h>

static double nowMs(void) {
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * tb.numer / tb.denom / 1e6;
}

static pid_t settingsPid(void) {
    for (NSRunningApplication *r in [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.apple.systempreferences"])
        if (!r.terminated) return r.processIdentifier;
    return 0;
}

static NSString *frontTitle(pid_t pid, AXUIElementRef *winOut) {
    if (winOut) *winOut = NULL;
    if (!pid) return nil;
    AXUIElementRef app = AXUIElementCreateApplication(pid), win = NULL;
    AXUIElementSetMessagingTimeout(app, 0.5);
    if (AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute, (CFTypeRef *)&win) != kAXErrorSuccess || !win) {
        CFArrayRef wins = NULL;
        if (AXUIElementCopyAttributeValue(app, kAXWindowsAttribute, (CFTypeRef *)&wins) == kAXErrorSuccess && wins && CFArrayGetCount(wins))
            win = (AXUIElementRef)CFRetain(CFArrayGetValueAtIndex(wins, 0));
        if (wins) CFRelease(wins);
    }
    CFRelease(app);
    if (!win) return nil;
    CFStringRef t = NULL;
    AXUIElementCopyAttributeValue(win, kAXTitleAttribute, (CFTypeRef *)&t);
    if (winOut) *winOut = win; else CFRelease(win);
    return (__bridge_transfer NSString *)t;
}

static unsigned countUnder(AXUIElementRef e, int depth, unsigned cap) {
    if (depth > 10 || cap == 0) return 0;
    CFArrayRef kids = NULL; unsigned n = 0;
    if (AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, (CFTypeRef *)&kids) == kAXErrorSuccess && kids) {
        CFIndex k = CFArrayGetCount(kids);
        for (CFIndex i = 0; i < k && n < cap; i++) n += 1 + countUnder((AXUIElementRef)CFArrayGetValueAtIndex(kids, i), depth + 1, cap - n);
        CFRelease(kids);
    }
    return n;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (!AXIsProcessTrusted()) { fprintf(stderr, "not trusted (Accessibility)\n"); return 1; }
        const int rounds = argc > 1 ? atoi(argv[1]) : 3;
        NSArray *panes = @[ @"com.apple.Displays-Settings.extension", @"com.apple.Wallpaper-Settings.extension",
                            @"com.apple.Appearance-Settings.extension", @"com.apple.systempreferences.GeneralSettings",
                            @"com.apple.Battery-Settings.extension", @"com.apple.Network-Settings.extension" ];
        printf("pane switch timing: %d round(s), System Settings %s\n", rounds, settingsPid() ? "already running (warm)" : "not running (first switch is a cold launch)");
        for (int r = 0; r < rounds; r++) for (NSString *p in panes) @autoreleasepool {
            NSString *before = frontTitle(settingsPid(), NULL) ?: @"";
            const double t0 = nowMs();
            [[NSWorkspace sharedWorkspace] openURL:[NSURL URLWithString:[@"x-apple.systempreferences:" stringByAppendingString:p]]];
            double tTitle = -1, tSettled = -1; NSString *title = nil; unsigned last = 0, same = 0, walks = 0;
            while (nowMs() - t0 < 15000) {
                AXUIElementRef win = NULL;
                NSString *t = frontTitle(settingsPid(), &win);
                if (tTitle < 0 && t.length && ![t isEqualToString:before]) { tTitle = nowMs() - t0; title = t; }
                if (tTitle >= 0 && win) {
                    unsigned n = countUnder(win, 0, 5000); walks++;
                    if (n == last && n > 0) { if (++same >= 3) { tSettled = nowMs() - t0; CFRelease(win); break; } }
                    else { same = 0; last = n; }
                }
                if (win) CFRelease(win);
                usleep(5000);
            }
            printf("%-46s title %7.0f ms  content %7.0f ms  (%u elements, %u walks) \"%s\"\n", p.UTF8String, tTitle, tSettled, last, walks,
                   title.UTF8String ?: "?");
            fflush(stdout);
            usleep(1500000);
        }
    }
    return 0;
}
