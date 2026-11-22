#!/usr/bin/env python3
"""userdriver cleanup must never press a key blindly. Compiles a copy against a fake AX tree; sends no input."""
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FAKE = '''
static NSMutableArray<NSString *> *gTabs;
static NSUInteger gSel;
static bool gFront, gPressFails;
static NSString *const gApp = @"app", *const gWin = @"window";

static AXError fakeCopy(AXUIElementRef e, CFStringRef attribute, CFTypeRef *out) {
    NSString *o = (__bridge NSString *)(CFTypeRef)e, *a = (__bridge NSString *)attribute;
    id v = nil;
    if ([o isEqual:gApp]) {
        if ([a isEqual:@"AXFrontmost"]) v = gFront ? @YES : @NO;
        else if ([a isEqual:@"AXFocusedWindow"] && gTabs.count) v = gWin;
    } else if ([o isEqual:gWin]) {
        if (!gTabs.count) return kAXErrorInvalidUIElement;
        if ([a isEqual:@"AXRole"]) v = @"AXWindow";
        else if ([a isEqual:@"AXTitle"]) v = gTabs[gSel];
        else if ([a isEqual:@"AXChildren"]) v = gTabs.count > 1 ? [gTabs copy] : @[];
    } else {
        if ([a isEqual:@"AXRole"]) v = @"AXRadioButton";
        else if ([a isEqual:@"AXTitle"]) v = o;
    }
    if (!v) return kAXErrorNoValue;
    *out = CFBridgingRetain(v);
    return kAXErrorSuccess;
}
static AXError fakePerform(AXUIElementRef e, CFStringRef action) {
    if (!CFEqual(action, kAXPressAction)) return kAXErrorSuccess;
    if (gPressFails) return kAXErrorCannotComplete;
    gSel = [gTabs indexOfObject:(__bridge NSString *)(CFTypeRef)e];
    return kAXErrorSuccess;
}
static void fakePost(CGEventTapLocation tap, CGEventRef e) {
    if (CGEventGetType(e) != kCGEventKeyDown) return;
    const int64_t k = CGEventGetIntegerValueField(e, kCGKeyboardEventKeycode);
    fprintf(stderr, "K%lld ", k);
    if (k == 13 && gTabs.count) { [gTabs removeObjectAtIndex:gSel]; if (gSel && gSel >= gTabs.count) gSel--; }
}
'''
MAIN = '''
int main(int argc, char **argv) {       // FRONT PRESS_FAILS SELECTED TITLE...
    @autoreleasepool {
        gFront = atoi(argv[1]); gPressFails = atoi(argv[2]); gSel = atoi(argv[3]);
        gTabs = [NSMutableArray array];
        for (int i = 4; i < argc; i++) [gTabs addObject:@(argv[i])];
        closeTestTabs(nil, (AXUIElementRef)(__bridge CFTypeRef)gApp, (AXUIElementRef)(__bridge CFTypeRef)gWin);
        fprintf(stderr, "| %s", [gTabs componentsJoinedByString:@","].UTF8String);
    }
    return 0;
}
'''


class CleanupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        with open(os.path.join(ROOT, 'tools', 'anim', 'userdriver.m')) as f:
            src = f.read()
        src = src.replace('int main(int argc, char **argv) {', 'int realMain(int argc, char **argv) {')
        src = src.replace('CGEventPost(', 'fakePost(').replace('usleep(', 'noSleep(')
        src = src.replace('AXUIElementCopyAttributeValue(', 'fakeCopy(').replace('AXUIElementPerformAction(', 'fakePerform(')
        anchor = 'static volatile sig_atomic_t gStop'
        src = src.replace(anchor, '#define noSleep(x) ((void)(x))\n' + FAKE + '\n' + anchor, 1) + MAIN
        path = os.path.join(d, 'u.m')
        with open(path, 'w') as f:
            f.write(src)
        cls.exe = os.path.join(d, 'u')
        subprocess.check_call(['clang', '-fobjc-arc', '-w', '-framework', 'Cocoa', '-framework', 'ApplicationServices',
                               path, '-o', cls.exe])
        if '_CGEventPost' in subprocess.check_output(['nm', '-u', cls.exe], universal_newlines=True).split():
            raise RuntimeError('the test binary could send real input')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def clean(self, tabs, selected=0, front=1, press_fails=0):
        r = subprocess.run([self.exe, str(front), str(press_fails), str(selected)] + tabs,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
        keys, left = r.stderr.split('| ')
        return keys.split(), [t for t in left.split(',') if t]

    def test_last_tab_gets_one_key(self):       # the reported bug: 78 more presses after the window had closed
        self.assertEqual(self.clean(['E5 page']), (['K13'], []))

    def test_no_test_tab_no_key(self):
        self.assertEqual(self.clean(['Mail']), ([], ['Mail']))
        self.assertEqual(self.clean(['Mail', 'News']), ([], ['Mail', 'News']))

    def test_background_test_tab_is_selected(self):
        self.assertEqual(self.clean(['Mail', 'E5 page', 'News']), (['K13'], ['Mail', 'News']))

    def test_two_test_tabs(self):
        self.assertEqual(self.clean(['E5 a', 'Mail', 'E5 b']), (['K13', 'K13'], ['Mail']))

    def test_no_key_without_focus(self):
        self.assertEqual(self.clean(['E5 page'], front=0), ([], ['E5 page']))

    def test_no_key_if_tab_cannot_be_selected(self):
        self.assertEqual(self.clean(['Mail', 'E5 page'], press_fails=1), ([], ['Mail', 'E5 page']))


if __name__ == '__main__':
    unittest.main()
