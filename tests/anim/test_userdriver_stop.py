#!/usr/bin/env python3
"""userdriver must release held keys when stopped. Compiles a copy whose CGEventPost only records; sends no input."""
import os
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FAKE = '''#include <ApplicationServices/ApplicationServices.h>
#include <stdio.h>
void fakePost(CGEventTapLocation tap, CGEventRef e) {
    const CGEventType t = CGEventGetType(e);
    const bool cmd = CGEventGetFlags(e) & kCGEventFlagMaskCommand;
    const char k = t == kCGEventFlagsChanged ? (cmd ? 'D' : 'U') : t == kCGEventKeyDown ? 'D' : t == kCGEventKeyUp ? 'U' : t == kCGEventLeftMouseDown ? 'd' : t == kCGEventLeftMouseUp ? 'u' : '-';
    fprintf(stderr, "%c %lld\\n", k, CGEventGetIntegerValueField(e, kCGKeyboardEventKeycode));
}
'''


class StopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        with open(os.path.join(ROOT, 'tools', 'anim', 'userdriver.m')) as f:
            src = f.read()
        src = src.replace('CGEventPost(', 'fakePost(').replace('AXIsProcessTrusted()', 'true')
        src = src.replace('com.apple.Safari', 'invalid.test.none')      # never activates Safari
        src = src.replace('enum { kLeft', 'void fakePost(CGEventTapLocation, CGEventRef);\nenum { kLeft', 1)
        for name, text in (('u.m', src), ('fake.c', FAKE)):
            with open(os.path.join(d, name), 'w') as f:
                f.write(text)
        cls.exe = os.path.join(d, 'u')
        subprocess.check_call(['clang', '-fobjc-arc', '-framework', 'Cocoa', '-framework', 'ApplicationServices',
                               os.path.join(d, 'u.m'), os.path.join(d, 'fake.c'), '-o', cls.exe])
        syms = subprocess.check_output(['nm', '-u', cls.exe], universal_newlines=True).split()
        if '_CGEventPost' in syms:
            raise RuntimeError('the test binary could send real input')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def stop(self, step, after):
        p = subprocess.Popen([self.exe, 'session', '0.1', str(step), '4'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             universal_newlines=True)
        time.sleep(after)
        t = time.monotonic()
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0)
        self.assertLess(time.monotonic() - t, 1.0)
        held = set()
        for kind, code in (line.split() for line in err.splitlines()):
            if kind in 'Dd':
                held.add((kind.lower(), code))
            elif kind in 'Uu':
                held.discard(('d', code))
        self.assertEqual(held, set())
        return err

    def test_mission_control_closes_with_escape(self):
        self.assertIn('U 53', self.stop(0, 1.5))

    def test_space_switch_returns(self):
        self.assertIn('U 123', self.stop(2, 1.2))

    def test_scroll_stops(self):
        self.stop(3, 1.5)

    def test_cmd_tab_releases_command(self):
        self.assertIn('U 55', self.stop(4, 0.9))

    def stop_after_event(self, event, nth=1):
        p = subprocess.Popen([self.exe, 'session', '0.1', '4', '4'], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             universal_newlines=True, bufsize=1)
        seen = []
        while seen.count(event) < nth:
            line = p.stderr.readline().strip()
            self.assertTrue(line, 'ended before ' + event)
            seen.append(line)
        time.sleep(0.03)
        p.send_signal(signal.SIGTERM)
        rest = p.stderr.read().split('\n')
        self.assertEqual(p.wait(10), 0)
        p.stderr.close()
        return [x for x in rest if x]

    def test_cut_before_tab_only_releases_command(self):
        self.assertEqual(self.stop_after_event('D 55'), ['U 55'])

    def test_cut_after_tab_only_releases_command(self):
        self.assertEqual(self.stop_after_event('U 48'), ['U 55'])

    def test_cut_between_switches_presses_nothing(self):
        self.assertEqual(self.stop_after_event('U 55'), [])

    def test_pause_is_cut(self):
        self.stop(1, 4.5)


if __name__ == '__main__':
    unittest.main()
