#!/usr/bin/env python3
"""ramcheck must pass clean memory and report an injected difference exactly (small sizes, a few seconds)."""
import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class RamCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.exe = os.path.join(cls.tmp.name, 'ramcheck')
        subprocess.check_call(['clang', '-O2', '-Wall', '-Werror', os.path.join(ROOT, 'tools', 'diag', 'ramcheck.c'), '-o', cls.exe])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_it(self, *args):
        r = subprocess.run([self.exe] + list(args), stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
        return r.returncode, r.stdout

    def lines(self, out):
        return {k: bytes(int(x, 16) for x in re.search('^%s +(.*)$' % k, out, re.M).group(1).split())
                for k in ('expected', 'read', 'reread')}

    def test_clean(self):
        rc, out = self.run_it('2', '64', '4', '7')
        self.assertEqual(rc, 0, out)
        self.assertIn('CLEAN', out)

    def test_single_byte_every_thread_range(self):
        for off in (0x100, 0x1000040, 0x2000a00, 0x3ffff00):
            rc, out = self.run_it('20', '64', '4', '7', '--inject', str(off))
            self.assertEqual(rc, 2, out)
            self.assertIn('pass=1 offset=%#x ' % off, out)
            self.assertIn('bytes=1 lanes=0x8', out)
            got = self.lines(out)
            self.assertEqual([i for i in range(64) if got['expected'][i] != got['read'][i]], [3])
            self.assertEqual(got['read'], got['reread'])

    def test_the_b54_shape(self):
        rc, out = self.run_it('20', '64', '4', '9', '--inject', str(0x2000a00), 'LINE')
        self.assertEqual(rc, 2, out)
        self.assertIn('bytes=16 lanes=0x8', out)

    def test_no_pass_is_incomplete(self):
        self.assertEqual(self.run_it('0.001', '64', '4', '7')[0], 3)


if __name__ == '__main__':
    unittest.main()
