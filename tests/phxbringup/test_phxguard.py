"""The everyday-desktop guard (tools/phxctl/phxguard.py, orch-73/74) against a fake machine."""
from pathlib import Path
import importlib.util, json, os, signal, subprocess, sys, tempfile, textwrap, time, unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('phxguard', str(ROOT / 'tools/phxctl/phxguard.py'))
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)
P.SHUTDOWN_WAIT, P.GRACE = 0.3, 0.3
BOOT, NEXT = 'CDDC64F5-B0D2-47BC-A773-02F464671C7A', 'CA5DD178-1A8F-431A-A906-9B92176AC1B9'
THIRD, FOURTH = 'FD3ABBBE-44E3-413A-B64F-4568064EBFD0', '0B8E6C1A-2D3F-4A5B-9C7D-1E2F3A4B5C6D'
GOOD = dict({'debug.' + n: '0' for n in P.ZERO}, **{'debug.' + n: str(v) for n, v in
                                                     list(P.WANT.items()) + list(P.PROFILE.items())})
BT = ('2026-11-24 02:53:39.124 Df kernel[0:6d63] (apfs) apfs_pagein:15350: disk1s8 ino 1 pl_offset 0 f_offset 3661824 '
      'size 4096 file size 0 error 94 (bluetoothd)')
TEXT = '2026-11-24 12:10:00.000 Df kernel[0:1] Text page corruption detected for pid 99'


class Fake:
    def __init__(self, boot=BOOT, **values):
        self.values = dict(GOOD, **{'kern.bootsessionuuid': boot, 'kern.willshutdown': '0'})
        self.values.update(values)
        self.armed = self.cleared = self.reboots = self.ejects = 0
        self.arm_ok = self.clear_ok = self.absent = True
        self.mounted = False
        self.uid = os.getuid()

    def sysctl(self, name):
        return self.values.get(name)

    def boot(self):
        return self.values['kern.bootsessionuuid']

    def nvram_arm(self):
        self.armed += self.arm_ok
        return self.arm_ok

    def nvram_clear(self):
        self.cleared += 1
        return self.clear_ok

    def sync(self):
        pass

    def nvram_absent(self):
        return self.absent

    def reboot(self):
        self.reboots += 1
        return True

    def console_uid(self):
        return self.uid

    def ventoy_mounted(self):
        return self.mounted

    def eject_ventoy(self):
        self.ejects += 1
        self.mounted = False
        return True


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        for sub in ('gpu', 'run', 'db', 'log', 'shared'):
            (self.d / sub).mkdir()
        self.p = P.Paths(*(str(self.d / s) for s in ('gpu', 'run', 'db', 'log', 'shared')))
        Path(self.p.daily_on).touch()
        self.clock = [0.0]

    def tearDown(self):
        self.tmp.cleanup()

    def phxboot_log(self, boot=BOOT, tail='done 12:01:00\n'):
        Path(self.p.boot_log).write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\neveryday desktop\n'
                                         'NVRAM verified clear\nguard ready (daily)\n%s' % (boot, tail))

    def guard(self, mode='daily', sys=None, boot=BOOT, done=True, ready=True, restart=False):
        Path(self.p.mode).write_text('%s %s\n' % (boot, mode))
        if not restart and os.path.isfile(self.p.journal):
            try:                                             # a test scenario starts this boot afresh
                j = json.loads(Path(self.p.journal).read_text())
                j['boots'] = [b for b in j['boots'] if b.get('boot') != boot]
                Path(self.p.journal).write_text(json.dumps(j))
            except (ValueError, KeyError, TypeError):
                pass
        if done:
            self.phxboot_log(boot)
        elif not os.path.exists(self.p.boot_log):
            self.phxboot_log(boot, tail='')                  # phxboot's section of this boot, not done yet
        g = P.Guard(sys or Fake(boot=boot), self.p, now=lambda: self.clock[0])
        self.assertTrue(g.start())
        if ready and not restart:
            g.line('Filtering the log data using "process == kernel"')
            self.assertTrue(g.ready())
        return g

    def down(self, g):
        g.sys.values['kern.willshutdown'] = '1'

    def armed(self):
        return Path(self.p.daily_next).exists()

    def journal(self):
        return json.loads(Path(self.p.journal).read_text())['boots']

    def ask(self, boot=BOOT):
        Path(self.p.request).write_text(boot + '\n')

    def test_healthy_accelerated_session_arms_at_a_verified_shutdown(self):
        g = self.guard()
        self.assertEqual(Path(self.p.ready).read_text(), '%s daily ready\n' % BOOT)
        g.tick()
        self.assertTrue(g.done)
        self.down(g)
        self.assertTrue(g.finish())
        token = Path(self.p.daily_next).read_text()
        self.assertEqual(token, Path(self.p.armed).read_text())          # the two halves phxboot compares
        self.assertTrue(token.startswith(BOOT + ' ') and len(token.strip()) > 40)
        self.assertEqual(g.sys.armed, 1)
        self.assertTrue(self.journal()[-1]['ended']['armed'])

    def test_sigterm_without_a_verified_shutdown_never_arms_even_when_asked(self):
        g = self.guard()
        g.tick()
        self.ask()
        self.assertFalse(g.finish())                         # launchctl bootout with a pending request
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.request).exists())     # used up
        self.assertIn('no verified system shutdown (kern.willshutdown stayed 0)', self.journal()[-1]['ended']['why'])

    def test_never_ready_never_arms(self):
        g = self.guard(mode='off', ready=False)
        g.tick()
        self.down(g)
        self.assertFalse(g.finish())
        self.assertIn('the guard never became ready', self.journal()[-1]['ended']['why'])

    def test_ready_needs_the_live_reader_and_zero_counters(self):
        Path(self.p.mode).write_text('%s daily\n' % BOOT)
        self.phxboot_log(tail='')
        f = Fake(**{'debug.phx_vm_faults': '1'})
        g = P.Guard(f, self.p, now=lambda: self.clock[0])
        g.start()
        self.assertFalse(g.ready())                          # no stream yet
        g.line('Filtering the log data using "x"')
        self.assertFalse(g.ready())                          # a counter not 0
        f.values['debug.phx_vm_faults'] = '0'
        del f.values['debug.phx_tlb_timeouts']
        self.assertFalse(g.ready())                          # a counter missing
        f.values['debug.phx_tlb_timeouts'] = '0'
        g.reader_alive = lambda: False
        self.assertFalse(g.ready())                          # the reader died
        g.reader_alive = lambda: True
        self.assertTrue(g.ready())
        self.assertTrue(g.is_ready)

    def test_mode_of_another_boot_never_watches(self):
        Path(self.p.mode).write_text('%s daily\n' % NEXT)
        self.assertFalse(P.Guard(Fake(), self.p).start())

    def test_integrity_on_accelerated_boot_turns_daily_off_and_reboots_once(self):
        for evidence in ('counter', 'kernel', 'b65'):
            with self.subTest(evidence=evidence):
                self.reset()
                g = self.guard()
                if evidence == 'counter':
                    g.sys.values['debug.phx_vm_faults'] = '1'
                    g.tick()
                else:
                    g.line(TEXT if evidence == 'kernel' else BT)
                self.assertEqual(g.sys.reboots, 1)
                self.assertFalse(Path(self.p.daily_on).exists())
                self.assertGreaterEqual(g.sys.cleared, 1)
                self.down(g)
                self.ask()
                self.assertFalse(g.finish())
                self.assertFalse(self.armed())
                if evidence == 'b65':
                    self.assertTrue(self.journal()[-1]['evidence'][0].startswith('B-65'))
                g.tick()
                g.line(TEXT.replace('99', '100'))
                self.assertEqual(g.sys.reboots, 1)               # once

    def test_evidence_in_the_shutdown_takes_the_arming_back(self):
        g = self.guard()
        g.tick()
        self.down(g)
        self.assertTrue(g.finish())
        self.assertTrue(self.armed())
        g.line(BT)                                           # bluetoothd dies in the shutdown
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.armed).exists())
        self.assertFalse(g.armed)
        self.assertGreaterEqual(g.sys.cleared, 1)
        self.assertEqual(self.journal()[-1]['ended']['how'], 'disarmed in the shutdown')

    def test_integrity_on_gpu_off_boot_only_blocks(self):
        g = self.guard(mode='off')
        g.line(BT)
        self.assertEqual(g.sys.reboots, 0)
        self.assertTrue(Path(self.p.daily_on).exists())
        self.down(g)
        self.ask()
        self.assertFalse(g.finish())                         # not even on request: this session saw it
        g2 = self.guard(mode='off', boot=NEXT)
        self.down(g2)
        self.assertFalse(g2.finish())                        # the next session: blocked
        g3 = self.guard(mode='off', boot=NEXT)
        self.down(g3)
        self.ask(NEXT)
        self.assertTrue(g3.finish())                         # the owner asks: armed, block cleared
        self.assertFalse(Path(self.p.block).exists())

    def test_request_of_another_user_or_boot_is_ignored(self):
        for uid, boot in ((os.getuid() + 1, BOOT), (os.getuid(), NEXT), (None, BOOT)):
            with self.subTest(uid=uid, boot=boot):
                Path(self.p.block).write_text('earlier boot\n')
                g = self.guard(mode='off')
                g.sys.uid = uid
                self.down(g)
                self.ask(boot)
                self.assertFalse(g.finish())
                self.assertTrue(Path(self.p.block).exists())

    def test_gap_blocks(self):
        g = self.guard()
        del g.sys.values['debug.phx_hang_kills']
        g.tick()
        self.down(g)
        self.assertFalse(g.finish())
        self.assertIn('phx_hang_kills unreadable', Path(self.p.block).read_text())
        self.assertEqual(g.sys.reboots, 0)

    def test_previous_boot_without_an_end_blocks_until_the_owner_asks(self):
        for asked in (False, True):
            with self.subTest(asked=asked):
                Path(self.p.journal).write_text(json.dumps({'boots': [{'boot': NEXT, 'mode': 'daily', 'ended': None}]}))
                if os.path.exists(self.p.block):
                    os.remove(self.p.block)
                g = self.guard(mode='off')                   # an accelerated boot would not even start (below)
                g.tick()
                self.down(g)
                if asked:
                    self.ask()
                self.assertEqual(g.finish(), asked)
                self.assertIn('did not end through the guard', Path(self.p.log).read_text())

    def test_profile_mismatch_reboots_without_turning_daily_off(self):
        g = self.guard(sys=Fake(**{'debug.nvaccel_iop_sse': '0'}))
        g.tick()
        self.assertEqual(g.sys.reboots, 1)
        self.assertTrue(Path(self.p.daily_on).exists())
        self.assertIn('nvaccel_iop_sse=0', Path(self.p.block).read_text())
        self.down(g)
        self.assertFalse(g.finish())

    def test_phxboot_section_is_this_boots(self):
        g = self.guard(done=False)
        self.phxboot_log(boot=NEXT)                          # another boot's section only
        self.assertIsNone(g.phxboot_done())
        with open(self.p.boot_log, 'a') as f:
            f.write('== 2026-11-24 13:00:00 phxboot\nboot %s\nguard ready (daily)\n' % BOOT)
        self.assertIsNone(g.phxboot_done())
        with open(self.p.boot_log, 'a') as f:
            f.write('done 13:01:00\n== 2026-11-24 14:00:00 phxboot\nboot %s\nM2 failed (x)\n' % NEXT)
        self.assertTrue(g.phxboot_done())                    # a later boot's failure is not ours
        with open(self.p.boot_log, 'a') as f:
            f.write('boot %s\n' % BOOT)
        self.assertIsNone(g.phxboot_done())

    def test_phxboot_failure_after_done_never_arms(self):
        g = self.guard()
        g.tick()
        with open(self.p.boot_log, 'a') as fh:
            fh.write('M2 failed (WindowServer report after one-boot test startup): PhxAMDFB off, rebooting\n')
        self.down(g)
        self.ask()
        self.assertFalse(g.finish())

    def test_phxboot_never_done_is_a_gap(self):
        g = self.guard(done=False)
        self.phxboot_log(tail='')
        self.clock[0] = P.DONE_LIMIT + 1
        g.tick()
        self.assertIn('phxboot not done', Path(self.p.block).read_text())

    def test_failed_or_unverified_nvram_leaves_nothing_armed_and_says_so(self):
        g = self.guard()
        g.sys.arm_ok = False
        g.sys.clear_ok = False
        g.tick()
        self.down(g)
        self.assertFalse(g.finish())
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.armed).exists())
        self.assertIn('NVRAM phxfb-boot not verifiably cleared', Path(self.p.block).read_text())

    def test_daily_off_never_arms(self):
        Path(self.p.daily_on).unlink()
        g = self.guard()
        g.tick()
        self.down(g)
        self.assertFalse(g.finish())

    def test_phxboot_section_with_its_real_inner_headers(self):
        g = self.guard(done=False)
        Path(self.p.boot_log).write_text(
            '== 2026-11-24 11:27:40 phxboot\nboot %s\neveryday desktop: one accelerated boot\nguard ready (daily)\n'
            '== watchdog: existing hardware watchdog required ==\nwatchdog ok\n== load firmware ==\nPFP ok\n'
            '== AUTOLOAD_RLC ==\n== SMU 0x3, 0x2, EnableGfxImu(param=1) (linux order) ==\n'
            'armed and released at 11:27:50; agdc 1\nWindowServer pid 203, frames on the panel 2213\ndone 11:28:30\n'
            '== 2026-11-24 12:00:11 phxboot\nboot %s\nM2 failed (x)\n' % (BOOT, NEXT))
        self.assertTrue(g.phxboot_done())

    def reset(self):
        Path(self.p.daily_on).touch()
        for path in (self.p.block, self.p.daily_next, self.p.armed, self.p.journal):
            if os.path.exists(path):
                os.remove(path)

    def test_watching_goes_on_until_the_arming(self):
        # evidence, a counter or a lost reader in the last seconds before the arming: no arming
        import threading
        for what in ('line', 'counter', 'reader'):
            with self.subTest(what=what):
                self.reset()
                g = self.guard(mode='off' if what == 'line' else 'daily')
                g.tick()
                self.down(g)
                if what == 'line':
                    threading.Timer(0.1, lambda: g.line(TEXT)).start()
                elif what == 'counter':
                    threading.Timer(0.1, lambda: g.sys.values.__setitem__('debug.phx_fence_rejects', '1')).start()
                else:
                    t0 = time.monotonic()
                    g.reader_alive = lambda: time.monotonic() - t0 < 0.1
                self.assertFalse(g.finish())
                self.assertFalse(self.armed())
                self.assertFalse(Path(self.p.armed).exists())
        self.reset()
        g = self.guard()
        g.tick()
        self.down(g)
        self.assertTrue(g.finish())                          # a quiet last moment keeps it
        self.assertTrue(self.armed() and Path(self.p.armed).exists())

    def test_a_guard_killed_part_way_leaves_no_valid_arming(self):
        # the armed record comes last: killed while NVRAM is written, only daily-next exists (phxboot refuses it)
        g = self.guard()
        g.tick()
        self.down(g)

        def killed():
            raise KeyboardInterrupt('SIGKILL')
        g.sys.nvram_arm = killed
        with self.assertRaises(KeyboardInterrupt):
            g.finish()
        self.assertTrue(self.armed())
        self.assertFalse(Path(self.p.armed).exists())

    def test_final_journal_write_failure_takes_the_arming_back(self):
        g = self.guard()
        g.tick()
        self.down(g)
        real = g.save
        g.save = lambda **e: False if 'ended' in e else real(**e)
        self.assertFalse(g.finish() and False)
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.armed).exists())

    def test_restart_within_the_boot_is_a_gap_the_request_cannot_lift(self):
        g = self.guard(mode='off')
        g2 = self.guard(mode='off', restart=True)            # the same boot again
        self.assertIn('the guard restarted within this boot', g2.gaps)
        g2.line('Filtering the log data')
        self.assertFalse(g2.ready())
        self.down(g2)
        self.ask()
        self.assertFalse(g2.finish())

    def test_unwritable_block_file_still_decides(self):
        os.mkdir(self.p.block)                               # every block write fails
        g = self.guard(mode='off')
        g.line(BT)
        self.down(g)
        self.ask()
        self.assertFalse(g.finish())
        self.assertIn('block file not written', g.problems)
        os.rmdir(self.p.block)
        # the next boot: no block file, but the journal says the last boot saw evidence
        g2 = self.guard(mode='off', boot=NEXT)
        self.down(g2)
        self.assertFalse(g2.finish())
        self.assertIn('blocked until the owner asks', self.journal()[-1]['ended']['why'])
        g3 = self.guard(mode='off', boot=NEXT, restart=True)
        self.assertTrue(g3.gaps)                             # a restart of that boot: no arming either

    def test_journal_first_and_the_armed_record_last(self):
        g = self.guard()
        g.tick()
        self.down(g)
        order = []
        real_save, real_arm = g.save, g.sys.nvram_arm
        label = lambda e: ('journal-armed' if e['ended'].get('armed') else 'prepared' if e['ended'].get('prepared')
                           else 'save') if 'ended' in e else 'save'
        g.save = lambda **e: (order.append(label(e)), real_save(**e))[1]
        g.sys.nvram_arm = lambda: (order.append('nvram'), real_arm())[1]
        real_write = P.write_atomic

        def write(path, text):
            order.append(os.path.basename(path))
            return real_write(path, text)
        P.write_atomic = write
        try:
            self.assertTrue(g.finish())
        finally:
            P.write_atomic = real_write
        steps = [o for o in order if o in ('phxboot-daily-next', 'nvram', 'prepared', 'phxguard.armed', 'journal-armed')]
        self.assertEqual(steps, ['phxboot-daily-next', 'nvram', 'prepared', 'phxguard.armed', 'journal-armed'])

    def test_confirmation_not_written_takes_the_arming_back(self):
        g = self.guard()
        g.tick()
        self.down(g)
        real_save = g.save
        g.save = lambda **e: False if e.get('ended', {}).get('armed') else real_save(**e)
        self.assertFalse(g.finish())
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.armed).exists())
        self.assertGreaterEqual(g.sys.cleared, 1)

    def nvfail(self):
        return Path(self.p.daily_on).parent / 'phxboot-nvfail'

    def clean_records(self):
        self.reset()
        if os.path.isdir(self.p.boot_log):
            os.rmdir(self.p.boot_log)
        elif os.path.exists(self.p.boot_log):
            os.remove(self.p.boot_log)
        if self.nvfail().exists():
            self.nvfail().unlink()

    def refused_even_when_asked(self, g):
        self.down(g)
        self.ask()
        self.assertFalse(g.finish())
        self.assertFalse(self.armed())                       # the next boot stays GPU-off

    def test_nvram_failure_of_this_boot_means_no_arming_even_when_asked(self):
        for source in ('marker', 'log'):
            with self.subTest(source=source):
                self.clean_records()
                if source == 'marker':
                    self.nvfail().write_text(BOOT + '\n')
                    self.phxboot_log()
                else:
                    Path(self.p.boot_log).write_text('== 2026-11-24 13:00:00 phxboot\nboot %s\nkill switch present\n'
                                                     'NVRAM phxfb-boot still answers\n' % BOOT)
                g = self.guard(mode='off', done=False)       # e.g. started by watch-now after a later clean read
                self.assertTrue(any(p.startswith('phxboot could not verify its NVRAM clear in this boot (%s)' % source)
                                    for p in g.problems), g.problems)
                self.refused_even_when_asked(g)

    def test_no_record_of_this_boots_nvram_state_is_uncertain(self):
        # no marker and no usable section: uncertain, no arming, though NVRAM reads absent now and the owner asks
        for broken in ('no section', 'unreadable log', 'no positive line'):
            with self.subTest(broken=broken):
                self.clean_records()
                if broken == 'no section':
                    Path(self.p.boot_log).write_text('== 2026-11-24 13:00:00 phxboot\nboot %s\n' % NEXT)
                elif broken == 'unreadable log':
                    os.mkdir(self.p.boot_log)
                else:
                    Path(self.p.boot_log).write_text('== 2026-11-24 13:00:00 phxboot\nboot %s\nkill switch\n' % BOOT)
                try:
                    g = self.guard(mode='off', done=False)
                    self.assertTrue(any('uncertain' in p for p in g.problems), g.problems)
                    self.refused_even_when_asked(g)
                finally:
                    self.clean_records()

    def test_another_boots_marker_does_not_count(self):
        self.nvfail().write_text(NEXT + '\n')
        g = self.guard(mode='off')
        self.assertEqual(g.problems, [])

    def test_reader_lost_in_the_last_pause_stops_the_armed_record(self):
        g = self.guard()
        g.tick()
        self.down(g)
        real_save = g.save

        def save(**e):
            if e.get('ended', {}).get('prepared') and not e['ended'].get('armed'):
                g.reader_alive = lambda: False               # the stream breaks right after the preparation
            return real_save(**e)
        g.save = save
        self.assertFalse(g.finish())
        self.assertFalse(Path(self.p.armed).exists())
        self.assertFalse(self.armed())
        self.assertIn('kernel log reader ended during the arming', g.gaps)

    def test_counter_in_the_last_pause_stops_the_armed_record(self):
        g = self.guard()
        g.tick()
        self.down(g)
        real_save = g.save

        def save(**e):
            if e.get('ended', {}).get('prepared') and not e['ended'].get('armed'):
                g.sys.values['debug.phx_hang_kills'] = '1'
            return real_save(**e)
        g.save = save
        self.assertFalse(g.finish())
        self.assertFalse(Path(self.p.armed).exists())

    def test_earlier_block_lifted_only_by_an_arming_phxboot_accepted(self):
        Path(self.p.block).write_text('earlier\n')
        g = self.guard(mode='off')
        self.down(g)
        self.ask()
        self.assertTrue(g.finish())                          # asked: armed, block file removed
        # the next boot came up GPU-off (phxboot refused the tokens): the block stands
        g2 = P.Guard(Fake(boot=NEXT), self.p, now=lambda: self.clock[0])
        Path(self.p.mode).write_text('%s off\n' % NEXT)
        g2.start()
        self.assertTrue(g2.earlier_block)
        # had it come up accelerated (both tokens matched), the block would be lifted
        j = json.loads(Path(self.p.journal).read_text())
        j['boots'] = [b for b in j['boots'] if b['boot'] != NEXT]
        Path(self.p.journal).write_text(json.dumps(j))
        Path(self.p.mode).write_text('%s daily\n' % NEXT)
        g3 = P.Guard(Fake(boot=NEXT), self.p, now=lambda: self.clock[0])
        g3.start()
        self.assertFalse(g3.earlier_block)

    def test_unproven_shutdown_needs_the_owner_next_time(self):
        g = self.guard(mode='off')
        self.assertFalse(g.finish())                         # no kern.willshutdown
        self.assertTrue(self.journal()[-1]['ended']['blocked'])
        g2 = self.guard(mode='off', boot=NEXT)
        self.down(g2)
        self.assertFalse(g2.finish())
        self.assertIn('blocked until the owner asks', self.journal()[-1]['ended']['why'])

    def test_gpu_off_boot_without_a_verifiably_clear_nvram_never_arms(self):
        f = Fake()
        f.absent = False
        g = self.guard(mode='off', sys=f)
        self.down(g)
        self.ask()
        self.assertFalse(g.finish())
        self.assertIn('NVRAM phxfb-boot not verifiably absent on this GPU-off boot', g.problems)

    def test_killed_just_before_the_armed_record_leaves_a_gpu_off_boot(self):
        g = self.guard()
        g.tick()
        self.down(g)
        real_write = P.write_atomic

        def write(path, text):
            if path == self.p.armed:
                raise KeyboardInterrupt('SIGKILL')
            return real_write(path, text)
        P.write_atomic = write
        try:
            with self.assertRaises(KeyboardInterrupt):
                g.finish()
        finally:
            P.write_atomic = real_write
        self.assertTrue(self.armed())                        # daily-next and NVRAM, but no armed record:
        self.assertFalse(Path(self.p.armed).exists())        # phxboot refuses that (test_daily_boot)

    def test_evidence_during_the_arming_cancels_it(self):
        import threading
        g = self.guard(mode='off')
        self.down(g)
        real_arm = g.sys.nvram_arm

        def arm():
            threading.Thread(target=g.line, args=(BT,)).start()   # arrives while finish() holds the lock
            return real_arm()
        g.sys.nvram_arm = arm
        self.assertFalse(g.finish())
        self.assertFalse(self.armed())
        self.assertFalse(Path(self.p.armed).exists())

    def test_daily_flag_that_cannot_be_removed_still_disarms_and_reboots(self):
        os.remove(self.p.daily_on)
        os.mkdir(self.p.daily_on)
        Path(self.p.daily_on, 'x').touch()                   # a non-empty directory: os.remove fails
        g = self.guard()
        g.sys.values['debug.phx_vm_faults'] = '1'
        g.tick()
        self.assertEqual(g.sys.reboots, 1)
        self.assertGreaterEqual(g.sys.cleared, 1)
        self.assertTrue(any(p.startswith('daily mode flag not removed') for p in g.problems))

    def test_earlier_block_keeps_an_accelerated_boot_from_ready(self):
        Path(self.p.journal).write_text(json.dumps({'boots': [{'boot': NEXT, 'mode': 'off',
                                                               'ended': {'armed': False, 'blocked': True}}]}))
        Path(self.p.mode).write_text('%s daily\n' % BOOT)
        g = P.Guard(Fake(), self.p, now=lambda: self.clock[0])
        g.start()
        g.line('Filtering the log data')
        self.assertFalse(g.ready())

    def test_block_carried_in_the_journal_until_the_owner_asks(self):
        os.mkdir(self.p.block)                               # block file never writable in this test
        g = self.guard(mode='off')
        g.line(BT)
        self.down(g)
        self.assertFalse(g.finish())
        for boot in (NEXT, THIRD):                           # two healthy boots later, still blocked
            g = self.guard(mode='off', boot=boot)
            self.down(g)
            self.assertFalse(g.finish())
            self.assertTrue(self.journal()[-1]['ended']['blocked'])
        os.rmdir(self.p.block)                               # still no block file: the journal alone carries it
        g = self.guard(mode='off', boot=FOURTH)
        self.down(g)
        self.assertFalse(g.finish())
        g = self.guard(mode='off', boot=FOURTH)
        self.down(g)
        Path(self.p.request).write_text(FOURTH)
        self.assertTrue(g.finish())                          # the owner asks: lifted

    def test_damaged_or_unwritable_journal_blocks(self):
        Path(self.p.journal).write_text('{"boots": [1, 2')
        g = self.guard(mode='off')
        self.down(g)
        self.assertFalse(g.finish())
        self.assertIn('journal unreadable', Path(self.p.block).read_text())
        self.reset()
        Path(self.p.journal).write_text('not json')
        Path(self.p.mode).write_text('%s daily\n' % BOOT)
        g = P.Guard(Fake(), self.p, now=lambda: self.clock[0])
        g.start()
        g.line('Filtering the log data')
        self.assertFalse(g.ready())                          # no accelerated start over a damaged journal
        self.reset()
        os.mkdir(self.p.journal)                             # can be neither read nor written
        g = self.guard(mode='off')
        self.down(g)
        self.assertFalse(g.finish())
        self.assertIn('journal', Path(self.p.block).read_text())
        self.assertIn('journal not reliable', Path(self.p.log).read_text())

    def test_accelerated_boot_not_ready_over_an_earlier_unended_boot(self):
        Path(self.p.journal).write_text(json.dumps({'boots': [{'boot': NEXT, 'mode': 'off', 'ended': None}]}))
        Path(self.p.mode).write_text('%s daily\n' % BOOT)
        g = P.Guard(Fake(), self.p, now=lambda: self.clock[0])
        g.start()
        g.line('Filtering the log data')
        self.assertFalse(g.ready())

    def test_request_must_be_a_small_regular_file_not_a_link(self):
        real = Path(self.tmp.name) / 'elsewhere'
        real.write_text(BOOT + '\n')
        for kind in ('link', 'dir', 'long'):
            with self.subTest(kind=kind):
                self.reset()
                Path(self.p.block).write_text('earlier boot\n')
                g = self.guard(mode='off')
                self.down(g)
                if kind == 'link':
                    os.symlink(str(real), self.p.request)
                elif kind == 'dir':
                    os.mkdir(self.p.request)
                else:
                    Path(self.p.request).write_text(BOOT + ' ' + 'x' * 200)
                self.assertFalse(g.finish())
                if kind == 'dir':
                    os.rmdir(self.p.request)
                self.assertFalse(os.path.lexists(self.p.request))
                self.assertTrue(real.exists())               # the link's target is untouched

    def test_nvram_is_verified(self):
        calls = []
        answers = {}

        def fake_run(*args, timeout=20):
            calls.append(args)
            return answers.get(args, (0, ''))
        real = P.run
        P.run = fake_run
        try:
            s = P.System()
            answers[('/usr/sbin/nvram', 'phxfb-boot')] = (0, 'phxfb-boot\t1\n')
            self.assertTrue(s.nvram_arm())
            answers[('/usr/sbin/nvram', 'phxfb-boot')] = (0, 'phxfb-boot\t0\n')
            self.assertFalse(s.nvram_arm())                  # not 1
            answers[('/usr/sbin/nvram', 'phxfb-boot')] = (0, 'phxfb-boot\t1\n')
            answers[('/usr/sbin/nvram', 'IONVRAM-FORCESYNCNOW-PROPERTY=phxfb')] = (1, 'error')
            self.assertFalse(s.nvram_arm())                  # the forced sync failed
            self.assertFalse(s.nvram_clear())
            answers[('/usr/sbin/nvram', 'IONVRAM-FORCESYNCNOW-PROPERTY=phxfb')] = (0, '')
            answers[('/usr/sbin/nvram', 'phxfb-boot')] = (1, "nvram: Error getting variable - 'phxfb-boot': "
                                                              "(iokit/common) data was not found\n")
            self.assertTrue(s.nvram_clear())
            answers[('/usr/sbin/nvram', 'phxfb-boot')] = (1, 'nvram: some other error\n')
            self.assertFalse(s.nvram_clear())                # not a plain "not found"
        finally:
            P.run = real

    def test_ventoy_is_ejected_once_in_its_own_thread(self):
        g = self.guard()
        g.sys.mounted = True
        g.tick()
        g.ventoy_thread.join(5)
        self.assertEqual(g.sys.ejects, 1)
        g.sys.mounted = True                                 # mounted again later (the backup): left alone
        self.clock[0] += 10
        g.tick()
        self.assertEqual(g.sys.ejects, 1)
        g2 = self.guard(mode='off')
        self.clock[0] += P.VENTOY_WINDOW + 1
        g2.sys.mounted = True
        g2.tick()
        self.assertEqual(g2.sys.ejects, 0)


class SignalTests(unittest.TestCase):
    """main() for real in its own process: SIGTERM ends the watch and the arming decision is made."""

    def test_sigterm_with_shutdown_arms_and_without_does_not(self):
        for shutting in ('1', '0'):
            with self.subTest(willshutdown=shutting), tempfile.TemporaryDirectory() as d:
                for sub in ('gpu', 'run', 'db', 'log', 'shared'):
                    os.mkdir(os.path.join(d, sub))
                Path(d, 'gpu', 'phxboot-daily').touch()
                Path(d, 'run', 'phxguard.mode').write_text('%s off\n' % BOOT)
                Path(d, 'log', 'phxboot.log').write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\n'
                                                         'kill switch present\nNVRAM verified clear\n' % BOOT)
                runner = textwrap.dedent('''
                    import importlib.util, os, subprocess, sys
                    spec = importlib.util.spec_from_file_location('phxguard', sys.argv[1])
                    P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)
                    P.SHUTDOWN_WAIT, P.GRACE = 0.5, 0.5
                    class Fake(P.System):
                        def sysctl(self, name):
                            return {'kern.bootsessionuuid': sys.argv[3], 'kern.willshutdown': sys.argv[4]}.get(name)
                        def stream(self):
                            return subprocess.Popen(['/bin/sh', '-c', 'echo Filtering the log data; sleep 60'],
                                                    stdout=subprocess.PIPE, universal_newlines=True)
                        def nvram_arm(self): open(sys.argv[2] + '/nvram', 'w').write('armed'); return True
                        def nvram_clear(self): return True
                        def nvram_absent(self): return True
                        def sync(self): pass
                        def console_uid(self): return os.getuid()
                        def ventoy_mounted(self): return False
                    d = sys.argv[2]
                    sys.exit(P.main(Fake(), P.Paths(d + '/gpu', d + '/run', d + '/db', d + '/log', d + '/shared')))
                ''')
                p = subprocess.Popen([sys.executable, '-c', runner, str(ROOT / 'tools/phxctl/phxguard.py'), d, BOOT,
                                      shutting])
                for _ in range(100):
                    if Path(d, 'run', 'phxguard.ready').exists():
                        break
                    time.sleep(0.1)
                self.assertTrue(Path(d, 'run', 'phxguard.ready').exists())
                p.send_signal(signal.SIGTERM)
                self.assertEqual(p.wait(timeout=10), 0)
                self.assertEqual(Path(d, 'gpu', 'phxboot-daily-next').exists(), shutting == '1')
                self.assertEqual(Path(d, 'nvram').exists(), shutting == '1')


if __name__ == '__main__':
    unittest.main()
