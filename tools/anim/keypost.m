// Key-to-panel latency, the key side (orch-90): posts one letter key at a time to a running app (Terminal.app) as a
// keyboard would (CGEvent key down/up to that process) and prints the moment of each post on the mach clock, which
// tools/iosurf/scanlat samples the panel against. Before every key it checks that the app is the active one and that
// the frontmost window on screen is its test window (left edge and width), and stops otherwise (no keys elsewhere).
// Needs the Accessibility permission of the app it runs from (Terminal). Letters only: no Return, no control keys.
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices keypost.m -o keypost
// Usage: keypost <pid> <win_x> <win_width> <keys> <interval_ms>   "key <i> <mach_ns>" per key, "stop <why>" on refusal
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

// The frontmost ordinary window on screen (CGWindowList: no Accessibility round trip to the app, which a busy
// Terminal answers late) must belong to `pid` and have the test window's left edge and width.
static BOOL focused_is_ours(pid_t pid, int x, int w, char *why, size_t whylen)
{
    // the app must also be the active one (its key window gets the keys): NSWorkspace learns that only through its
    // notifications, so let this tool's run loop take them first
    [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    const pid_t active = NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier;
    if (active != pid) { snprintf(why, whylen, "active app pid %d", (int)active); return NO; }
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly |
                                                                 kCGWindowListExcludeDesktopElements, kCGNullWindowID));
    for (NSDictionary *win in list) {
        if ([win[(id)kCGWindowLayer] intValue] != 0) continue;
        CGRect r;
        if (!CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)win[(id)kCGWindowBounds], &r)) break;
        const int owner = [win[(id)kCGWindowOwnerPID] intValue];
        snprintf(why, whylen, "front window pid %d x %d w %d", owner, (int)r.origin.x, (int)r.size.width);
        return owner == pid && (int)r.origin.x == x && (int)r.size.width == w;
    }
    snprintf(why, whylen, "no front window");
    return NO;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 6) { fprintf(stderr, "usage: keypost pid win_x win_width keys interval_ms\n"); return 2; }
        const pid_t pid = atoi(argv[1]);
        const int wx = atoi(argv[2]), ww = atoi(argv[3]), keys = atoi(argv[4]);
        const useconds_t gap = (useconds_t)atoi(argv[5]) * 1000;
        if (!AXIsProcessTrusted()) { printf("stop no Accessibility permission\n"); return 1; }
        // virtual key codes of a..z on an ANSI layout; the letter itself is set as the event's text as well
        static const CGKeyCode code[26] = {0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32,
                                           9, 13, 7, 16, 6};
        for (int i = 0; i < keys; i++) {
            char why[96];
            if (!focused_is_ours(pid, wx, ww, why, sizeof why)) {
                printf("stop focus left the test window at key %d (%s)\n", i, why);
                return 1;
            }
            const int l = i % 26;
            UniChar ch = 'a' + l;
            CGEventRef down = CGEventCreateKeyboardEvent(NULL, code[l], true), up = CGEventCreateKeyboardEvent(NULL, code[l], false);
            CGEventKeyboardSetUnicodeString(down, 1, &ch);
            CGEventKeyboardSetUnicodeString(up, 1, &ch);
            const uint64_t t = now_ns();
            CGEventPostToPid(pid, down);
            CGEventPostToPid(pid, up);
            CFRelease(down);
            CFRelease(up);
            printf("key %d %llu\n", i, (unsigned long long)t);
            fflush(stdout);
            usleep(gap);
        }
    }
    return 0;
}
