// Drives a human-like desktop session with synthetic input, for the RX16 accelerated-desktop stress test (E5).
// Needs the Accessibility permission of the app it runs from (System Settings > Privacy & Security > Accessibility);
// `userdriver check` asks for it. Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices userdriver.m -o userdriver
// Usage:
//   userdriver check                 prints whether input may be posted, and asks for the permission if not
//   userdriver fit APP               moves APP's front window to fill the screen below the menu bar
//   userdriver session SECONDS       loops: Mission Control, App Expose, space switches, Cmd-Tab, scrolling under the
//                                    pointer (both directions), Notification Center and Control Center from the menu bar
// SIGTERM or SIGINT ends a session at once, after releasing held keys and closing what the current step opened.
// Never types text and never sends Cmd-Q or any other closing shortcut. Escape closes whatever it opened.
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <signal.h>
#include <stdio.h>
#include <unistd.h>

static volatile sig_atomic_t gStop;
static void onStop(int sig) { (void)sig; gStop = 1; }
static void nap(double s) { if (!gStop) usleep((useconds_t)(s * 1e6)); }   // a signal cuts it short

enum { kLeft = 123, kRight = 124, kDown = 125, kUp = 126, kTab = 48, kEsc = 53 };

static void key(CGKeyCode code, CGEventFlags flags) {
    CGEventRef d = CGEventCreateKeyboardEvent(NULL, code, true), u = CGEventCreateKeyboardEvent(NULL, code, false);
    CGEventSetFlags(d, flags);
    CGEventSetFlags(u, flags);
    CGEventPost(kCGHIDEventTap, d);
    usleep(30000);
    CGEventPost(kCGHIDEventTap, u);
    CFRelease(d);
    CFRelease(u);
}

static void cmdTab(int presses) {   // holds Command while Tab is pressed, as a person switching apps does
    CGEventRef cd = CGEventCreateKeyboardEvent(NULL, 55, true), cu = CGEventCreateKeyboardEvent(NULL, 55, false);
    CGEventSetFlags(cd, kCGEventFlagMaskCommand);
    CGEventPost(kCGHIDEventTap, cd);
    for (int i = 0; i < presses; i++) {
        nap(0.25);
        if (gStop) break;   // only release Command
        key(kTab, kCGEventFlagMaskCommand);
    }
    nap(0.4);
    CGEventPost(kCGHIDEventTap, cu);
    CFRelease(cd);
    CFRelease(cu);
}

static void moveTo(CGPoint p) {
    CGEventRef e = CGEventCreateMouseEvent(NULL, kCGEventMouseMoved, p, kCGMouseButtonLeft);
    CGEventPost(kCGHIDEventTap, e);
    CFRelease(e);
}

static void click(CGPoint p) {
    moveTo(p);
    usleep(80000);
    CGEventRef d = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseDown, p, kCGMouseButtonLeft);
    CGEventRef u = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseUp, p, kCGMouseButtonLeft);
    CGEventPost(kCGHIDEventTap, d);
    usleep(60000);
    CGEventPost(kCGHIDEventTap, u);
    CFRelease(d);
    CFRelease(u);
}

static void scroll(CGPoint at, int pixelsPerStep, int steps) {   // trackpad-like pixel scrolling at 60 events/s
    moveTo(at);
    for (int i = 0; i < steps && !gStop; i++) {
        CGEventRef e = CGEventCreateScrollWheelEvent(NULL, kCGScrollEventUnitPixel, 1, pixelsPerStep);
        CGEventPost(kCGHIDEventTap, e);
        CFRelease(e);
        usleep(16000);
    }
}

static void say(const char *what) {
    time_t t = time(NULL);
    char ts[16];
    strftime(ts, sizeof ts, "%H:%M:%S", localtime(&t));
    printf("%s %s\n", ts, what);
    fflush(stdout);
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc >= 2 && !strcmp(argv[1], "check")) {
            NSDictionary *opts = @{(__bridge NSString *)kAXTrustedCheckOptionPrompt: @YES};
            const bool ok = AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)opts);
            printf("%s\n", ok ? "trusted" : "not trusted: approve this app under Privacy & Security > Accessibility");
            return ok ? 0 : 1;
        }
        if (argc == 3 && !strcmp(argv[1], "fit")) {   // fill the screen below the menu bar with APP's front window
            if (!AXIsProcessTrusted()) { fprintf(stderr, "not trusted\n"); return 1; }
            NSRunningApplication *app = nil;
            for (NSRunningApplication *r in NSWorkspace.sharedWorkspace.runningApplications)
                if ([r.localizedName isEqualToString:@(argv[2])]) app = r;
            if (!app) { fprintf(stderr, "%s is not running\n", argv[2]); return 2; }
            [app activateWithOptions:0];
            AXUIElementRef a = AXUIElementCreateApplication(app.processIdentifier);
            CFTypeRef w = NULL;
            if (AXUIElementCopyAttributeValue(a, kAXFocusedWindowAttribute, &w) != kAXErrorSuccess || !w) {
                CFRelease(a); fprintf(stderr, "no focused window\n"); return 3;
            }
            const CGRect s = CGDisplayBounds(CGMainDisplayID());
            const CGFloat bar = NSScreen.mainScreen.frame.size.height - NSScreen.mainScreen.visibleFrame.size.height
                                - NSScreen.mainScreen.visibleFrame.origin.y;
            CGPoint pos = CGPointMake(s.origin.x, s.origin.y + bar);
            CGSize size = CGSizeMake(s.size.width, s.size.height - bar);
            AXValueRef pv = AXValueCreate(kAXValueCGPointType, &pos), sv = AXValueCreate(kAXValueCGSizeType, &size);
            AXUIElementSetAttributeValue((AXUIElementRef)w, kAXPositionAttribute, pv);
            AXUIElementSetAttributeValue((AXUIElementRef)w, kAXSizeAttribute, sv);
            CFRelease(pv); CFRelease(sv); CFRelease(w); CFRelease(a);
            printf("fitted %s to %.0fx%.0f at %.0f,%.0f\n", argv[2], size.width, size.height, pos.x, pos.y);
            return 0;
        }
        if (argc == 2 && !strcmp(argv[1], "list")) {   // window titles of Safari and Finder, for checking a cleanup
            for (NSRunningApplication *r in NSWorkspace.sharedWorkspace.runningApplications) {
                if (![r.bundleIdentifier isEqualToString:@"com.apple.Safari"] && ![r.bundleIdentifier isEqualToString:@"com.apple.finder"]) continue;
                AXUIElementRef a = AXUIElementCreateApplication(r.processIdentifier);
                CFArrayRef wins = NULL;
                const AXError err = AXUIElementCopyAttributeValue(a, kAXWindowsAttribute, (CFTypeRef *)&wins);
                printf("%s: %ld windows (AX %d)\n", r.localizedName.UTF8String, wins ? (long)CFArrayGetCount(wins) : 0L, (int)err);
                for (CFIndex i = 0; wins && i < CFArrayGetCount(wins); i++) {
                    CFStringRef t = NULL;
                    AXUIElementCopyAttributeValue((AXUIElementRef)CFArrayGetValueAtIndex(wins, i), kAXTitleAttribute, (CFTypeRef *)&t);
                    printf("  %s\n", t ? [(__bridge NSString *)t UTF8String] : "(no title)");
                    if (t) CFRelease(t);
                }
                if (wins) CFRelease(wins);
                CFRelease(a);
            }
            return 0;
        }
        if (argc == 2 && !strcmp(argv[1], "cleanup")) {   // close what the test sessions opened, nothing else
            if (!AXIsProcessTrusted()) { fprintf(stderr, "not trusted\n"); return 1; }
            unsigned closedTabs = 0, closedWindows = 0;
            for (NSRunningApplication *r in NSWorkspace.sharedWorkspace.runningApplications) {
                const bool safari = [r.bundleIdentifier isEqualToString:@"com.apple.Safari"];
                const bool finder = [r.bundleIdentifier isEqualToString:@"com.apple.finder"];
                if (!safari && !finder) continue;
                AXUIElementRef a = AXUIElementCreateApplication(r.processIdentifier);
                CFArrayRef wins = NULL;
                AXUIElementCopyAttributeValue(a, kAXWindowsAttribute, (CFTypeRef *)&wins);
                for (CFIndex i = 0; wins && i < CFArrayGetCount(wins); i++) {
                    AXUIElementRef w = (AXUIElementRef)CFArrayGetValueAtIndex(wins, i);
                    CFStringRef t = NULL;
                    AXUIElementCopyAttributeValue(w, kAXTitleAttribute, (CFTypeRef *)&t);
                    NSString *title = (__bridge_transfer NSString *)t ?: @"";
                    if (finder) {   // the folders the session opened
                        if ([@[@"Documents", @"Downloads", @"Applications", @"Belgeler", @"İndirilenler", @"Uygulamalar"] containsObject:title]) {
                            AXUIElementRef close = NULL;
                            if (AXUIElementCopyAttributeValue(w, kAXCloseButtonAttribute, (CFTypeRef *)&close) == kAXErrorSuccess && close) {
                                AXUIElementPerformAction(close, kAXPressAction); CFRelease(close); closedWindows++;
                                printf("closed Finder window %s\n", title.UTF8String);
                            }
                        }
                        continue;
                    }
                    // Safari: walk the window's tabs with Ctrl-Tab and close (Cmd-W) only the test pages ("E5 ...")
                    [r activateWithOptions:0];
                    AXUIElementPerformAction(w, kAXRaiseAction);
                    usleep(500000);
                    for (int guard = 0; guard < 80; guard++) {
                        CFStringRef ct = NULL;
                        AXUIElementCopyAttributeValue(w, kAXTitleAttribute, (CFTypeRef *)&ct);
                        NSString *now = (__bridge_transfer NSString *)ct ?: @"";
                        if ([now hasPrefix:@"E5 "]) {
                            key(13, kCGEventFlagMaskCommand);   // Cmd-W: close this tab
                            closedTabs++;
                            printf("closed Safari tab %s\n", now.UTF8String);
                            usleep(700000);
                        } else {
                            key(kTab, kCGEventFlagMaskControl);   // next tab
                            usleep(300000);
                        }
                    }
                }
                if (wins) CFRelease(wins);
                CFRelease(a);
            }
            printf("cleanup: %u test tabs, %u Finder windows closed\n", closedTabs, closedWindows);
            return 0;
        }
        // session SECONDS [STEPS [PAUSE]]: STEPS lists the step numbers to run (e.g. "0124": Mission Control, Expose,
        // space switch, Cmd-Tab), default all nine; PAUSE is the rest between steps in seconds, default 4.
        if ((argc < 3 || argc > 5) || strcmp(argv[1], "session")) return 64;
        if (!AXIsProcessTrusted()) { fprintf(stderr, "not trusted\n"); return 1; }
        const double seconds = atof(argv[2]);
        const char *only = argc >= 4 ? argv[3] : "012345678";
        const double pause = argc >= 5 ? atof(argv[4]) : 4.0;
        if (!*only || strspn(only, "012345678") != strlen(only) || pause < 0.5 || pause > 60) return 64;
        const CGRect s = CGDisplayBounds(CGMainDisplayID());   // points, origin top-left
        const CGPoint mid = CGPointMake(s.origin.x + s.size.width / 2, s.origin.y + s.size.height * 0.7);
        const CGPoint clock = CGPointMake(s.origin.x + s.size.width - 40, s.origin.y + 10);
        const CGPoint control = CGPointMake(s.origin.x + s.size.width - 150, s.origin.y + 10);
        const double start = [NSDate timeIntervalSinceReferenceDate];
        // every step starts from Safari, so an Escape never lands in the terminal that launched this
        NSRunningApplication *home = nil;
        for (NSRunningApplication *r in NSWorkspace.sharedWorkspace.runningApplications)
            if ([r.bundleIdentifier isEqualToString:@"com.apple.Safari"]) home = r;
        const size_t nOnly = strlen(only);
        signal(SIGTERM, onStop);
        signal(SIGINT, onStop);
        for (unsigned step = 0; !gStop && [NSDate timeIntervalSinceReferenceDate] - start < seconds; step++) {
            if (home) { [home activateWithOptions:0]; nap(0.4); }
            if (gStop) break;
            switch (only[step % nOnly] - '0') {
            case 0: say("mission control (ctrl-up)"); key(kUp, kCGEventFlagMaskControl); nap(3); key(kEsc, 0); break;
            case 1: say("app windows (ctrl-down)"); key(kDown, kCGEventFlagMaskControl); nap(3); key(kEsc, 0); break;
            case 2: say("space right then left (ctrl-right/left)"); key(kRight, kCGEventFlagMaskControl); nap(2);
                    key(kLeft, kCGEventFlagMaskControl); break;
            case 3: say("scroll down 6 s"); scroll(mid, -12, 360); break;
            case 4: say("cmd-tab"); cmdTab(1); nap(2); if (!gStop) cmdTab(1); break;
            case 5: say("scroll up 4 s"); scroll(mid, 12, 240); break;
            case 6: say("notification center (clock)"); click(clock); nap(3); key(kEsc, 0); break;
            case 7: say("control center (menu bar)"); click(control); nap(3); key(kEsc, 0); break;
            case 8: say("scroll fast down/up"); scroll(mid, -30, 120); if (!gStop) scroll(mid, 30, 120); break;
            }
            nap(pause);
        }
        say("session done");
        return 0;
    }
}
