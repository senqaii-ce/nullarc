// Drives a human-like desktop session with synthetic input, for the RX16 accelerated-desktop stress test (E5).
// Needs the Accessibility permission of the app it runs from (System Settings > Privacy & Security > Accessibility);
// `userdriver check` asks for it. Build: clang -fobjc-arc -framework Cocoa -framework ApplicationServices userdriver.m -o userdriver
// Usage:
//   userdriver check                 prints whether input may be posted, and asks for the permission if not
//   userdriver fit APP               moves APP's front window to fill the screen below the menu bar
//   userdriver session SECONDS       loops: Mission Control, App Expose, space switches, Cmd-Tab, scrolling under the
//                                    pointer (both directions), Notification Center and Control Center from the menu bar
// Never types text and never sends Cmd-Q or any other closing shortcut. Escape closes whatever it opened.
#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>
#include <stdio.h>
#include <unistd.h>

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
    for (int i = 0; i < presses; i++) { usleep(250000); key(kTab, kCGEventFlagMaskCommand); }
    usleep(400000);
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
    for (int i = 0; i < steps; i++) {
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
        if (argc != 3 || strcmp(argv[1], "session")) return 64;
        if (!AXIsProcessTrusted()) { fprintf(stderr, "not trusted\n"); return 1; }
        const double seconds = atof(argv[2]);
        const CGRect s = CGDisplayBounds(CGMainDisplayID());   // points, origin top-left
        const CGPoint mid = CGPointMake(s.origin.x + s.size.width / 2, s.origin.y + s.size.height * 0.7);
        const CGPoint clock = CGPointMake(s.origin.x + s.size.width - 40, s.origin.y + 10);
        const CGPoint control = CGPointMake(s.origin.x + s.size.width - 150, s.origin.y + 10);
        const double start = [NSDate timeIntervalSinceReferenceDate];
        // every step starts from Safari, so an Escape never lands in the terminal that launched this
        NSRunningApplication *home = nil;
        for (NSRunningApplication *r in NSWorkspace.sharedWorkspace.runningApplications)
            if ([r.bundleIdentifier isEqualToString:@"com.apple.Safari"]) home = r;
        for (unsigned step = 0; [NSDate timeIntervalSinceReferenceDate] - start < seconds; step++) {
            if (home) { [home activateWithOptions:0]; usleep(400000); }
            switch (step % 9) {
            case 0: say("mission control (ctrl-up)"); key(kUp, kCGEventFlagMaskControl); sleep(3); key(kEsc, 0); break;
            case 1: say("app windows (ctrl-down)"); key(kDown, kCGEventFlagMaskControl); sleep(3); key(kEsc, 0); break;
            case 2: say("space right then left (ctrl-right/left)"); key(kRight, kCGEventFlagMaskControl); sleep(2);
                    key(kLeft, kCGEventFlagMaskControl); break;
            case 3: say("scroll down 6 s"); scroll(mid, -12, 360); break;
            case 4: say("cmd-tab"); cmdTab(1); sleep(2); cmdTab(1); break;
            case 5: say("scroll up 4 s"); scroll(mid, 12, 240); break;
            case 6: say("notification center (clock)"); click(clock); sleep(3); key(kEsc, 0); break;
            case 7: say("control center (menu bar)"); click(control); sleep(3); key(kEsc, 0); break;
            case 8: say("scroll fast down/up"); scroll(mid, -30, 120); scroll(mid, 30, 120); break;
            }
            sleep(4);
        }
        say("session done");
        return 0;
    }
}
