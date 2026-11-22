#!/usr/bin/env python3
"""Tests of the B-53 runner and the crash watch: no Safari, no input, no GPU."""
import os
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [os.path.join(ROOT, 'tools', 'anim', 'b53lab'), os.path.join(ROOT, 'tools', 'phxctl')]
import b53lab  # noqa: E402
import crashwatch  # noqa: E402


class DetectorTest(unittest.TestCase):
    def setUp(self):
        self.said = []
        self.d = b53lab.Detector(self.said.append)

    def feed(self, t, raf, vis='visible', doc='a'):
        self.d.poll(t)
        self.d.beacon(t, {'doc': doc, 'raf': str(raf), 'vis': vis})

    def test_stalls_after_five_seconds(self):
        self.feed(0, 1)
        self.feed(1, 60)
        for t in range(2, 6):
            self.feed(t, 60)
        self.assertFalse(self.d.stalled)
        self.feed(6, 60)
        self.assertTrue(self.d.stalled and self.d.tripped)

    def test_never_advanced_is_no_stall(self):
        for t in range(12):
            self.feed(t, 1)
        self.assertFalse(self.d.tripped)

    def test_hidden_resets(self):
        self.feed(0, 1)
        self.feed(1, 60)
        for t in range(2, 20):
            self.feed(t, 60, 'hidden')
        for t in range(20, 25):
            self.feed(t, 60)
        self.assertFalse(self.d.tripped)
        self.feed(25, 60)
        self.assertTrue(self.d.tripped)

    def test_gap_is_recorded_and_resets(self):
        self.feed(0, 1)
        self.feed(1, 60)
        self.feed(9, 60)
        self.assertFalse(self.d.tripped)
        self.assertTrue(any('measurement gap:' in s for s in self.said))
        for t in range(10, 14):
            self.feed(t, 60)
        self.assertFalse(self.d.tripped)
        self.feed(14, 60)
        self.assertTrue(self.d.tripped)

    def test_resume_keeps_trip(self):
        self.feed(0, 1)
        for t in range(1, 7):
            self.feed(t, 60)
        self.feed(7, 99)
        self.assertFalse(self.d.stalled)
        self.assertTrue(self.d.tripped)
        self.assertIn('rAF RESUMED at 99', self.said)

    def stall(self):
        self.feed(0, 1)
        for t in range(1, 7):
            self.feed(t, 60)
        self.assertTrue(self.d.confirmed(6))

    def test_hiding_clears_the_current_stall_only(self):
        self.stall()
        self.feed(7, 60, 'hidden')
        self.assertFalse(self.d.stalled)
        self.assertTrue(self.d.tripped)
        self.feed(8, 60)
        self.assertFalse(self.d.confirmed(8))
        for t in range(9, 14):
            self.feed(t, 60)
        self.assertTrue(self.d.confirmed(13))

    def test_gap_clears_the_current_stall_only(self):
        self.stall()
        self.assertFalse(self.d.confirmed(9.5))
        self.d.poll(9.5)
        self.assertFalse(self.d.stalled)
        self.assertTrue(self.d.tripped)
        self.feed(10, 60)
        self.assertFalse(self.d.stalled)

    def test_resume_after_hidden_is_still_logged(self):
        self.stall()
        self.feed(7, 60, 'hidden')
        self.feed(8, 90)
        self.assertIn('rAF RESUMED at 90', self.said)

    def test_other_document_does_not_confirm(self):
        self.stall()
        self.feed(7, 1, doc='b')
        for t in range(8, 16):
            self.feed(t, 50, doc='b')
        self.assertTrue(self.d.stalled)
        self.assertFalse(self.d.confirmed(15))

    def test_new_document_must_advance_again(self):
        self.feed(0, 1)
        self.feed(1, 60)
        for t in range(2, 14):
            self.feed(t, 3, doc='b')
        self.assertFalse(self.d.tripped)


class LabTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shift = False
        self.lab = b53lab.Lab(self.tmp.name, probe=lambda: self.shift)
        self.lab.alert = lambda: None
        self.bursts = []
        self.lab.burst = lambda stoppable=True: self.bursts.append(1) or True

    def tearDown(self):
        self.lab.events.close()
        self.lab.beacons.close()
        self.tmp.cleanup()

    def test_observer_fires_once_per_hold(self):
        self.shift = True
        self.assertFalse(self.lab.obs.poll(0))
        self.assertTrue(self.lab.obs.poll(1.0))
        self.assertFalse(self.lab.obs.poll(3.0))
        self.shift = False
        self.lab.obs.poll(4.0)
        self.assertEqual(self.lab.obs.marks, 1)

    def test_stop_cuts_child_at_once(self):
        self.shift = True
        t = time.monotonic()
        self.assertFalse(self.lab.spawn('sleep', ['/bin/sleep', '10']))
        self.assertLess(time.monotonic() - t, 2.5)

    def test_no_child_after_stop(self):
        self.lab.det.tripped = True
        self.assertFalse(self.lab.spawn('must not start', ['/nonexistent']))

    def test_one_burst_if_still_stalled(self):
        self.stalled_now()
        self.lab.after_stop(0, 0)
        self.assertEqual(len(self.bursts), 1)

    def stalled_now(self, age=0.0):
        d = self.lab.det
        d.tripped = d.stalled = True
        d.vis, d.doc, d.tripped_doc, d.last = 'visible', 'a', 'a', time.monotonic() - age

    def test_no_burst_on_stale_beacon(self):
        self.stalled_now(age=4)
        self.lab.after_stop(0, 0)
        self.assertEqual(self.bursts, [])

    def test_no_burst_without_observer_confirmation(self):
        self.lab.obs.marks = 1
        self.lab.after_stop(0, 0, 0.1)
        self.assertEqual(self.bursts, [])

    def test_burst_with_observer_confirmation(self):
        self.lab.obs.marks = 1
        self.shift = True
        self.lab.after_stop(0, 0, 3)
        self.assertEqual(len(self.bursts), 1)

    def test_failed_step_is_incomplete(self):
        self.assertFalse(self.lab.spawn('fails', ['/usr/bin/false']))
        self.assertIn('fails rc=1', self.lab.incomplete)

    def test_pkill_of_gone_app_is_recorded(self):
        self.assertTrue(self.lab.spawn('quit', ['/usr/bin/pkill', '-x', 'no-such-process-b53'], may_be_gone=True))
        self.assertIsNone(self.lab.incomplete)
        with open(os.path.join(self.tmp.name, 'events.log')) as f:
            self.assertIn('already gone before quit', f.read())

    def test_deadline_cuts_a_step(self):
        self.lab.deadline = time.monotonic() + 0.2
        t = time.monotonic()
        self.assertFalse(self.lab.spawn('sleep', ['/bin/sleep', '10']))
        self.assertLess(time.monotonic() - t, 1.5)
        self.assertIsNone(self.lab.incomplete)

    def test_deadline_covers_steps_and_never_bursts(self):
        seen = []

        def spawn(label, argv, stoppable=True, may_be_gone=False):
            if self.lab.cut_wanted():
                return False
            seen.append(label)
            time.sleep(0.01)
            return True
        self.lab.spawn = spawn
        self.lab.wait = lambda s, stoppable=True: not self.lab.cut_wanted()
        t = time.monotonic()
        self.lab.e12(0.3)
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertGreater(len(seen), 5)
        self.assertEqual(self.bursts, [])
        self.assertIsNone(self.lab.deadline)

    def test_no_burst_if_recovered(self):
        self.lab.det.tripped = True
        self.lab.after_stop(0, 0)
        self.assertEqual(self.bursts, [])

    def test_server_serves_only_page_and_beacon(self):
        got = []
        s = b53lab.make_server(b'page', got.append, 0)
        try:
            base = 'http://127.0.0.1:%d' % s.server_address[1]
            self.assertEqual(urllib.request.urlopen(base + '/b53.html?run=1').read(), b'page')
            self.assertEqual(urllib.request.urlopen(base + '/beacon?doc=a&raf=7').status, 204)
            self.assertEqual(got, [{'doc': 'a', 'raf': '7'}])
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(base + '/b53lab.py')
        finally:
            s.shutdown()
            s.server_close()


class CrashWatchTest(unittest.TestCase):
    def test_parse_exits(self):
        head = '2026-11-22 05:59:31.450 I  runningboardd[213:10154] [com.apple.runningboard:ttl] '
        text = '\n'.join(head + s for s in (
            '[app<application.com.apple.Notes.11.22(501)>:17714] termination reported by launchd (2, 4, 4)',
            '[osservice<com.apple.bluetoothd>:162] termination reported by launchd (2, 10, 10)',
            '[app<application.com.apple.calculator.1.2(501)>:9] termination reported by launchd (2, 15, 15)'))
        e = crashwatch.parse_exits(text)
        self.assertEqual([(x['pid'], x['signal']) for x in e], [(17714, 4), (162, 10)])
        self.assertEqual([crashwatch.known_b57(x) for x in e], [True, False])

    def test_updated_old_report_is_seen(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'Notes-old.ips')
            open(p, 'w').close()
            before = crashwatch.snapshot((d,))
            self.assertEqual(crashwatch.changed(before, crashwatch.snapshot((d,))), [])
            os.utime(p, (1, 1))
            self.assertEqual(crashwatch.changed(before, crashwatch.snapshot((d,))), [('updated', p)])

    def test_unreadable_directory_is_not_no_new_report(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(OSError):
                crashwatch.snapshot((d, os.path.join(d, 'missing')))
            locked = os.path.join(d, 'locked')
            os.mkdir(locked, 0)
            try:
                with self.assertRaises(OSError):
                    crashwatch.snapshot((d, locked))
            finally:
                os.chmod(locked, 0o700)


if __name__ == '__main__':
    unittest.main()
