"""phxdaily.py (install, put back, watch-now) against a fake root and temp paths (orch-74: half installs and failed
put-backs are reported)."""
from pathlib import Path
import importlib.util, os, shutil, subprocess, tempfile, time, unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('phxdaily', str(ROOT / 'tools/phxctl/phxdaily.py'))
D = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(D)
OLD = Path.home() / 'rx16-build/out/screen-e26-r5-0b1ea2a-20261124/phxboot.sh.before'
BOOT = 'CDDC64F5-B0D2-47BC-A773-02F464671C7A'


class Machine:
    """A fake root and user shell over temp paths."""

    def __init__(self, fail=(), panel=False, state='64', accelerated=False, unload_after=0, agent_unload_after=0):
        self.fail, self.panel, self.state, self.accelerated = set(fail), panel, state, accelerated
        self.loaded, self.nvram, self.calls = False, set(), []
        self.unload_after, self.stopping = unload_after, 0     # prints that still show a guard being stopped
        self.agent_loaded, self.agent_unload_after, self.agent_stopping = False, agent_unload_after, 0
        self.user_calls = []

    def root(self, *args, timeout=60):
        a = [str(x) for x in args]
        self.calls.append(a)
        if any(f in ' '.join(a) for f in self.fail):
            return 1, 'injected failure'
        cmd = a[0]
        if cmd == '/usr/bin/install':
            shutil.copyfile(a[-2], a[-1])
            os.chmod(a[-1], int(a[a.index('-m') + 1], 8))
        elif cmd == '/bin/launchctl':
            if a[1] == 'bootstrap':
                if self.stopping:
                    return 5, 'Bootstrap failed: 5: Input/output error'
                self.loaded = True
            elif a[1] == 'bootout':
                if not self.loaded:
                    return 3, 'Boot-out failed: 3: No such process'
                self.loaded = False
                self.stopping = self.unload_after
            elif a[1] == 'print':
                if self.loaded:
                    return 0, 'state = running'
                if self.stopping:
                    self.stopping -= 1
                    return 0, 'state = SIGTERMed'
                return 113, 'Could not find service "local.phxguard" in domain for system'

            elif a[1] == 'kickstart':
                run = Path(self.run)
                boot, mode = (run / 'phxguard.mode').read_text().split()
                (run / 'phxguard.ready').write_text('%s %s ready\n' % (boot, mode))
        elif cmd == '/bin/rm':
            for p in a[2:]:
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass
        elif cmd == '/usr/bin/touch':
            Path(a[1]).touch()
        elif cmd == '/usr/sbin/nvram':
            if a[1] == '-d':
                self.nvram.discard(a[2])
            elif '=' in a[1] and not a[1].startswith('IONVRAM'):
                self.nvram.add(a[1].split('=')[0])
        elif cmd == '/bin/sh':
            return subprocess.run(a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True).returncode, ''
        return 0, ''

    def user(self, *args, timeout=60):
        a = [str(x) for x in args]
        self.user_calls.append(a)
        if a[0] == '/usr/sbin/sysctl':
            if a[2] == 'debug.nvaccelfb':
                return (0, '1\n') if self.accelerated else (1, "sysctl: unknown oid 'debug.nvaccelfb'")
            return 0, {'kern.bootsessionuuid': BOOT + '\n', 'debug.phx_gpu_state': self.state + '\n'}[a[2]]
        if a[0] == '/usr/sbin/nvram':
            if 'phxfb-boot' in self.nvram:
                return 0, 'phxfb-boot\t1'
            return 1, "nvram: Error getting variable - 'phxfb-boot': (iokit/common) data was not found"
        if a[0] == '/usr/bin/pmset':
            return 0, "Now drawing from 'AC Power'"
        if a[0] == '/usr/bin/git':
            return 0, ''
        if a[0] == '/usr/sbin/ioreg':
            if a[2] == 'IONDRVFramebuffer':
                return 0, '' if self.panel else '+-o IONDRVFramebuffer  <class IONDRVFramebuffer>'
            return 0, '+-o PhxAMDFB  <class PhxAMDFB>' if self.panel else ''
        if a[0] == '/bin/launchctl' and 'rx16-backup-reminder' in ' '.join(a[2:]):
            return self.agent(a)
        if a[0] == '/bin/launchctl':
            return (0 if self.loaded else 113), ''
        return 0, ''

    def agent(self, a):
        """The reminder LaunchAgent in the user's launchd: like the guard, SIGTERMed for a while after a bootout."""
        if a[1] == 'bootout':
            if not self.agent_loaded:
                return 3, 'Boot-out failed: 3: No such process'
            self.agent_loaded, self.agent_stopping = False, self.agent_unload_after
        elif a[1] == 'bootstrap':
            if self.agent_stopping:
                return 5, 'Bootstrap failed: 5: Input/output error'
            self.agent_loaded = True
        elif a[1] == 'print':
            if self.agent_loaded:
                return 0, 'state = running'
            if self.agent_stopping:
                self.agent_stopping -= 1
                return 0, 'state = SIGTERMed'
            return 113, 'Could not find service "local.rx16-backup-reminder" in domain for gui'
        return 0, ''


@unittest.skipUnless(OLD.exists(), 'needs the saved pre-E25 phxboot')
class DailyInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        for sub in ('gpu', 'run', 'db', 'log', 'LaunchDaemons', 'Desktop', 'LaunchAgents'):
            (self.d / sub).mkdir()
        shutil.copyfile(str(OLD), str(self.d / 'old'))
        shutil.copyfile(str(OLD), str(self.d / 'gpu/phxboot.sh'))
        (self.d / 'gpu/phxboot-off').touch()
        (self.d / 'log/phxboot.log').write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\n'
                                                'kill switch present: built-in probes only, no GPU initialization\n'
                                                'NVRAM verified clear\n' % BOOT)

    def tearDown(self):
        self.tmp.cleanup()

    def box(self, m, backup=()):
        m.run = str(self.d / 'run')
        return D.Box(g=self.d / 'gpu', plist=self.d / 'LaunchDaemons/local.phxguard.plist',
                     desktop=self.d / 'Desktop/Hizlandirmayi-Ac.command', run=self.d / 'run', db=self.d / 'db',
                     boot_log=self.d / 'log/phxboot.log', old=self.d / 'old', root=m.root, user=m.user,
                     agent=self.d / 'LaunchAgents/local.rx16-backup-reminder.plist',
                     backup_problems=lambda: list(backup))

    def installed(self):
        g = self.d / 'gpu'
        return {'phxboot': D.digest(g / 'phxboot.sh') == D.digest(D.SRC / 'phxboot.sh'),
                'guard': (g / 'phxguard.py').exists(), 'profile': (g / 'phxboot-daily-profile').exists(),
                'daily': (g / 'phxboot-daily').exists(),
                'plist': (self.d / 'LaunchDaemons/local.phxguard.plist').exists(),
                'button': (self.d / 'Desktop/Hizlandirmayi-Ac.command').exists(),
                'reminder': (self.d / 'LaunchAgents/local.rx16-backup-reminder.plist').exists()}

    def test_install(self):
        m = Machine()
        self.assertEqual(D.install(self.box(m)), [])
        self.assertTrue(all(self.installed().values()), self.installed())
        self.assertTrue(m.loaded)
        self.assertEqual(m.nvram, set())                     # arms nothing

    def test_install_over_a_running_guard_waits_until_it_is_gone(self):
        # 2026-11-24 16:18: the running guard was SIGTERMed by the bootout and still stopping; the bootstrap failed
        m = Machine(unload_after=3)
        m.loaded = True
        self.assertEqual(D.install(self.box(m)), [])
        self.assertTrue(m.loaded)
        self.assertTrue(all(self.installed().values()), self.installed())
        prints = [c for c in m.calls if c[:2] == ['/bin/launchctl', 'print']]
        self.assertEqual(len(prints), 4)                     # three while stopping, then gone

    def test_guard_that_never_unloads_stops_the_install_and_is_reported(self):
        real = D.UNLOAD_WAIT
        D.UNLOAD_WAIT = 1
        try:
            m = Machine(unload_after=10 ** 6)
            m.loaded = True
            bad = D.install(self.box(m))
        finally:
            D.UNLOAD_WAIT = real
        self.assertTrue(bad[0].startswith('the running guard did not unload'), bad)
        self.assertTrue(any(b.startswith('put back: the guard did not unload') for b in bad), bad)
        self.assertFalse((self.d / 'gpu/phxboot-daily').exists())
        self.assertEqual([c for c in m.calls if c[:2] == ['/bin/launchctl', 'bootstrap']], [])

    def test_install_over_a_stopping_reminder_waits_and_is_not_put_back(self):
        m = Machine(agent_unload_after=3)
        m.agent_loaded = True
        self.assertEqual(D.install(self.box(m)), [])
        self.assertTrue(m.agent_loaded and m.loaded)
        self.assertTrue(all(self.installed().values()), self.installed())
        prints = [c for c in m.user_calls if c[:2] == ['/bin/launchctl', 'print'] and 'rx16-backup-reminder' in c[2]]
        self.assertEqual(len(prints), 4)

    def test_each_query_and_pause_gets_only_what_is_left(self):
        timeouts = []

        def run(*a, timeout=60):
            timeouts.append(timeout)
            time.sleep(0.3)
            return 0, 'state = SIGTERMed'
        t0 = time.monotonic()
        self.assertFalse(D.service_gone(run, 'system/local.phxguard', seconds=2))
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertTrue(all(0 < x <= 2 for x in timeouts), timeouts)
        self.assertEqual(timeouts, sorted(timeouts, reverse=True))

    def test_refused_without_a_fresh_backup_and_nothing_touched(self):
        m = Machine()
        self.assertEqual(D.install(self.box(m, backup=['older than a day'])), ['backup: older than a day'])
        self.assertFalse(any(self.installed().values()))
        self.assertEqual([c for c in m.calls if c[0] != '/usr/bin/true'], [])

    def test_half_install_is_put_back(self):
        for step in ('bootstrap', '/usr/bin/touch', '-m 644 %s' % (D.SRC / 'phxguard.py')):
            with self.subTest(step=step):
                m = Machine(fail={step})
                bad = D.install(self.box(m))
                self.assertEqual(len(bad), 1, bad)               # the failure, and nothing left over
                self.assertFalse(any(self.installed().values()), self.installed())
                self.assertEqual(D.digest(self.d / 'gpu/phxboot.sh'), D.OLD_SHA)
                self.assertFalse(m.loaded)

    def test_failed_put_back_is_reported(self):
        m = Machine(fail={'bootstrap', '/usr/sbin/nvram -d phxfb-boot', '-m 755 %s' % (self.d / 'old')})
        m.nvram.add('phxfb-boot')
        bad = D.install(self.box(m))
        self.assertTrue(any(b.startswith('put back: NVRAM phxfb-boot still set') for b in bad), bad)
        self.assertTrue(any(b.startswith('put back: phxboot.sh NOT restored') for b in bad), bad)

    def test_failed_bootout_is_reported(self):
        m = Machine(fail={'touch'})
        real = m.root

        def root(*a, **k):
            if a[:2] == ('/bin/launchctl', 'bootout') and m.loaded:
                return 5, 'Boot-out failed: 5: Input/output error'
            return real(*a, **k)
        m.root = root
        bad = D.install(self.box(m))
        self.assertTrue(any('guard bootout failed' in b for b in bad), bad)

    def test_watch_now_only_on_a_real_gpu_off_boot(self):
        m = Machine()
        self.assertEqual(D.install(self.box(m)), [])
        self.assertEqual(D.watch_now(self.box(m)), [])
        self.assertEqual((self.d / 'run/phxguard.mode').read_text(), '%s off\n' % BOOT)
        m2 = Machine(panel=True, state='67', accelerated=True)
        bad = D.watch_now(self.box(m2))
        self.assertIn('PhxAMDFB is on the panel (or ioreg failed)', bad)
        self.assertIn("phx_gpu_state is '67', not 64", bad)
        self.assertIn('no IONDRVFramebuffer (or ioreg failed)', bad)
        self.assertIn('the accelerator is armed or unreadable (nvaccelfb: 1)', bad)
        self.assertNotIn('kickstart', ' '.join(' '.join(c) for c in m2.calls))

    def test_watch_now_refuses_a_boot_whose_nvram_clear_failed(self):
        m = Machine()
        self.assertEqual(D.install(self.box(m)), [])
        (self.d / 'gpu/phxboot-nvfail').write_text(BOOT + '\n')
        self.assertIn("phxboot's NVRAM clear failed in this boot (marker)", D.watch_now(self.box(m)))
        (self.d / 'gpu/phxboot-nvfail').unlink()
        with open(self.d / 'log/phxboot.log', 'a') as f:
            f.write('NVRAM forced sync failed\n')
        self.assertIn("phxboot's NVRAM clear failed in this boot (log)", D.watch_now(self.box(m)))
        (self.d / 'log/phxboot.log').write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\nkill switch present\n' % BOOT)
        self.assertIn('NVRAM state uncertain: no "NVRAM verified clear" from phxboot in this boot',
                      D.watch_now(self.box(m)))
        (self.d / 'log/phxboot.log').write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\n' % 'X' * 1)
        self.assertIn('NVRAM state uncertain: no phxboot section for this boot', D.watch_now(self.box(m)))
        (self.d / 'log/phxboot.log').unlink()
        (self.d / 'log/phxboot.log').mkdir()
        self.assertTrue(any(b.startswith('NVRAM state uncertain: phxboot log unreadable') for b in D.watch_now(self.box(m))))
        (self.d / 'log/phxboot.log').rmdir()
        (self.d / 'log/phxboot.log').write_text('== 2026-11-24 12:00:11 phxboot\nboot %s\nkill switch present\n'
                                                'NVRAM verified clear\n' % BOOT)
        m.nvram.add('phxfb-boot')
        self.assertIn('NVRAM phxfb-boot is not verifiably clear now', D.watch_now(self.box(m)))
        self.assertFalse((self.d / 'run/phxguard.ready').exists())

    def test_disable_reports_a_stuck_arming(self):
        m = Machine(fail={'/usr/sbin/nvram -d phxfb-boot'})
        m.nvram.add('phxfb-boot')
        (self.d / 'gpu/phxboot-daily').touch()
        bad = D.disable(self.box(m))
        self.assertEqual(len(bad), 1)
        self.assertTrue(bad[0].startswith('NVRAM phxfb-boot still set'), bad)
        self.assertFalse((self.d / 'gpu/phxboot-daily').exists())
        m2 = Machine(fail={'IONVRAM-FORCESYNCNOW'})
        self.assertEqual(D.disable(self.box(m2)), ['NVRAM forced sync failed: phxfb-boot not verifiably cleared'])

    def test_gpu_off_check_needs_a_plain_answer(self):
        m = Machine()
        real = m.user

        def user(*a, **k):
            if a[:3] == ('/usr/sbin/sysctl', '-n', 'debug.nvaccelfb'):
                return -1, 'TimeoutExpired'
            if a[:3] == ('/usr/sbin/sysctl', '-n', 'debug.phx_gpu_state'):
                return 0, ''
            return real(*a, **k)
        m.user = user
        bad = D.gpu_off_now(self.box(m))
        self.assertIn('the accelerator is armed or unreadable (nvaccelfb: TimeoutExpired)', bad)
        self.assertIn("phx_gpu_state is '', not 64", bad)


if __name__ == '__main__':
    unittest.main()
