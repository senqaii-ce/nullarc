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

    def test_transient_keeps_the_compared_value(self):
        rc, out = self.run_it('20', '64', '4', '7', '--inject', str(0x2000a08), 'TRANSIENT')
        self.assertEqual(rc, 2, out)
        self.assertIn('bytes=0', out)
        m = re.search(r'first offset=0x2000a08 expected=(\w+) compared=(\w+)', out)
        self.assertEqual(int(m.group(1), 16) ^ int(m.group(2), 16), 0x5a << 24)

    def variant(self, *edits):
        with open(os.path.join(ROOT, 'tools', 'diag', 'ramcheck.c')) as f:
            src = f.read()
        for old, new in zip(edits[::2], edits[1::2]):
            self.assertEqual(src.count(old), 1)
            src = src.replace(old, new)
        path = os.path.join(self.tmp.name, 'variant.c')
        with open(path, 'w') as f:
            f.write(src)
        exe = path[:-2]
        subprocess.check_call(['clang', '-O2', path, '-o', exe])
        r = subprocess.run([exe, '1', '64', '4', '7'], stdout=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotIn('CLEAN', r.stdout)
        self.assertEqual(r.returncode, 3, r.stdout)
        return r.stdout

    def test_unreadable_swap_is_incomplete(self):
        self.assertIn('cannot read', self.variant('"vm.swapusage"', '"vm.no_such_value"'))

    def test_unreadable_pressure_is_incomplete(self):
        self.assertIn('cannot read', self.variant('"kern.memorystatus_vm_pressure_level"', '"kern.no_such_value"'))

    def test_swap_growth_is_incomplete(self):
        self.assertIn('swap grew', self.variant('*v = u.xsu_used;', '{ static uint64_t n; *v = n++; }'))

    def test_critical_pressure_at_start_starts_no_writer(self):
        out = self.variant('return sysctlbyname("kern.memorystatus_vm_pressure_level", v, &n, NULL, 0) ? -1 : 0;',
                           '(void)n; *v = 4; return 0;',
                           'static void *writer(void *arg) {\n', 'static void *writer(void *arg) {\n    _exit(9);\n')
        self.assertIn('critical memory pressure at start', out)

    def test_final_check_before_clean(self):
        out = self.variant('    if (!why) why = condition(swap0, &swap, &level);', '    if (!why) why = "final check";')
        self.assertIn('pass 0 ok', out)
        self.assertIn('final check', out)

    def budget(self, text):
        return int(subprocess.run(['awk', '-f', os.path.join(ROOT, 'tools', 'diag', 'ram_budget.awk')], input=text,
                                  stdout=subprocess.PIPE, universal_newlines=True).stdout)

    def test_budget(self):
        stat = ('Mach Virtual Memory Statistics: (page size of %d bytes)\nPages free: %d.\nPages speculative: 999999.\n'
                'Pages purgeable: 999999.\nFile-backed pages: %d.\n')
        self.assertEqual(self.budget(stat % (4096, 262144, 1048576)), 1024 + 2048)
        self.assertEqual(self.budget(stat % (16384, 16384, 32768)), 256 + 256)
        self.assertEqual(self.budget(stat % (4096, 9000000, 0)), 8192)
        self.assertEqual(self.budget('nothing readable\n'), 0)

    def test_no_pass_is_incomplete(self):
        self.assertEqual(self.run_it('0.001', '64', '4', '7')[0], 3)


if __name__ == '__main__':
    unittest.main()
