// click <x> <y>: one left click at a global point (top-left origin), to make a test window key (orch-95: another app
// cannot activate a Terminal instance from a command-line tool any more). Needs the Accessibility permission.
#import <Cocoa/Cocoa.h>
int main(int argc, char **argv) { @autoreleasepool {
    if (argc < 3) { fprintf(stderr, "usage: click x y\n"); return 2; }
    const CGPoint p = CGPointMake(atof(argv[1]), atof(argv[2]));
    CGEventRef d = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseDown, p, kCGMouseButtonLeft);
    CGEventRef u = CGEventCreateMouseEvent(NULL, kCGEventLeftMouseUp, p, kCGMouseButtonLeft);
    CGEventPost(kCGHIDEventTap, d); usleep(50000); CGEventPost(kCGHIDEventTap, u);
    CFRelease(d); CFRelease(u);
} return 0; }
