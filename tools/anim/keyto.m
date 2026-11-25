// Types a string into a panel that is not an ordinary window (orch-99: the Apps view is a Spotlight panel above layer
// 0 and does not make Spotlight the active app): posts each letter to `pid` (CGEventPostToPid) only while that
// process shows an on-screen window with the given left edge, top and width at any layer, and stops otherwise.
// Letters a-z and space only. Prints "key <i> <mach_ns>" per key, "stop <why>" on refusal.
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices keyto.m -o keyto
// Usage: keyto <pid> <win_x> <win_y> <win_width> <text> <interval_ms>     (interval 0: as fast as posting goes)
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

static BOOL panel_shown(pid_t pid, int x, int y, int w)
{
    NSArray *list = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID));
    for (NSDictionary *win in list) {
        CGRect r;
        if ([win[(id)kCGWindowOwnerPID] intValue] == pid &&
            CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)win[(id)kCGWindowBounds], &r) &&
            (int)r.origin.x == x && (int)r.origin.y == y && (int)r.size.width == w)
            return YES;
    }
    return NO;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        if (argc < 7) { fprintf(stderr, "usage: keyto pid win_x win_y win_width text interval_ms\n"); return 2; }
        const pid_t pid = atoi(argv[1]);
        const int x = atoi(argv[2]), y = atoi(argv[3]), w = atoi(argv[4]);
        const char *text = argv[5];
        const useconds_t gap = (useconds_t)atoi(argv[6]) * 1000;
        if (!AXIsProcessTrusted()) { printf("stop no Accessibility permission\n"); return 1; }
        static const CGKeyCode code[26] = {0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32,
                                           9, 13, 7, 16, 6};
        for (int i = 0; text[i]; i++) {
            const char c = text[i];
            if (c != ' ' && (c < 'a' || c > 'z')) { printf("stop only a-z and space\n"); return 2; }
            if (!panel_shown(pid, x, y, w)) { printf("stop the panel is not on screen at key %d\n", i); return 1; }
            UniChar ch = (UniChar)c;
            const CGKeyCode k = c == ' ' ? 49 : code[c - 'a'];
            CGEventRef down = CGEventCreateKeyboardEvent(NULL, k, true), up = CGEventCreateKeyboardEvent(NULL, k, false);
            CGEventKeyboardSetUnicodeString(down, 1, &ch);
            CGEventKeyboardSetUnicodeString(up, 1, &ch);
            const uint64_t t = now_ns();
            CGEventPostToPid(pid, down);
            CGEventPostToPid(pid, up);
            CFRelease(down);
            CFRelease(up);
            printf("key %d %llu\n", i, (unsigned long long)t);
            fflush(stdout);
            if (gap) usleep(gap);
        }
    }
    return 0;
}
