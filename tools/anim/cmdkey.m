// Cmd+digit to an app as a keyboard would (orch-103: Safari tab switches, Cmd-1 / Cmd-2): posts the key to `pid`
// (CGEventPostToPid) only while that app is the active one and its frontmost ordinary window has the given left edge
// and width, and stops otherwise. Prints "key <digit> <mach_ns>" when posted, "stop <why>" on refusal.
// Needs the Accessibility permission of the app it runs from (Terminal). Digits 1-9 only.
// Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices cmdkey.m -o cmdkey
// Usage: cmdkey <pid> <win_x> <win_width> <digit>
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <mach/mach_time.h>
#include <stdio.h>

static uint64_t now_ns(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom;
}

static BOOL front_is_ours(pid_t pid, int x, int w, char *why, size_t whylen)
{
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
        if (argc < 5) { fprintf(stderr, "usage: cmdkey pid win_x win_width digit\n"); return 2; }
        const pid_t pid = atoi(argv[1]);
        const int wx = atoi(argv[2]), ww = atoi(argv[3]), d = atoi(argv[4]);
        if (d < 1 || d > 9) { printf("stop digits 1-9 only\n"); return 2; }
        if (!AXIsProcessTrusted()) { printf("stop no Accessibility permission\n"); return 1; }
        char why[96];
        if (!front_is_ours(pid, wx, ww, why, sizeof why)) { printf("stop %s\n", why); return 1; }
        static const CGKeyCode code[10] = {29, 18, 19, 20, 21, 23, 22, 26, 28, 25};   // ANSI 0..9
        UniChar ch = '0' + d;
        CGEventRef down = CGEventCreateKeyboardEvent(NULL, code[d], true), up = CGEventCreateKeyboardEvent(NULL, code[d], false);
        CGEventSetFlags(down, kCGEventFlagMaskCommand);
        CGEventSetFlags(up, kCGEventFlagMaskCommand);
        CGEventKeyboardSetUnicodeString(down, 1, &ch);
        CGEventKeyboardSetUnicodeString(up, 1, &ch);
        const uint64_t t = now_ns();
        CGEventPostToPid(pid, down);
        CGEventPostToPid(pid, up);
        CFRelease(down);
        CFRelease(up);
        printf("key %d %llu\n", d, (unsigned long long)t);
    }
    return 0;
}
