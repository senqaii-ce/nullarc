"""Exercise the real daemon callback and recovery script without power/GPU actions."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('PHX_WAKE_RECOVERY_SCRIPT', ROOT / 'tools/phxwake/phxwake-recover.sh')).read_text()
assert 'G=/Users/Shared/gpu\n' in SOURCE
assert 'ALLOW=/Library/GPUBundles/nvmtl-allow.txt\n' in SOURCE
assert 'exec >>/var/log/phxwake.log 2>&1' in SOURCE
SCRIPT = SOURCE.replace('G=/Users/Shared/gpu\n', 'G="$TEST_ROOT/gpu"\n')
SCRIPT = SCRIPT.replace('ALLOW=/Library/GPUBundles/nvmtl-allow.txt\n', 'ALLOW="$TEST_ROOT/allow"\n')
SCRIPT = SCRIPT.replace('/var/log/phxwake.log', '"$TEST_ROOT/wake.log"')

MOCK = '''#!/bin/bash
name=${0##*/}
printf '%s %s\\n' "$name" "$*" >> "$TEST_ROOT/calls"
case "$name" in
 id) echo "${TEST_UID:-0}" ;;
 nvram)
   case "$1" in
    phxfb-boot) [[ -f "$TEST_ROOT/armed" ]] ;;
    -d)
      [[ "${DELETE_FAIL:-0}" == 0 ]] || exit 1
      [[ "${DELETE_STICKY:-0}" == 1 ]] || rm -f "$TEST_ROOT/armed"
      exit 0 ;;
    IONVRAM-FORCESYNCNOW-PROPERTY=phxfb) exit "${COMMIT_STATUS:-0}" ;;
    *) exit 99 ;;
   esac ;;
 sync) exit "${SYNC_STATUS:-0}" ;;
 shutdown)
   [[ -f "$TEST_ROOT/gpu/phxboot-off" ]] || exit 91
   [[ ! -e "$TEST_ROOT/gpu/phxboot-desktop-once" && ! -e "$TEST_ROOT/gpu/phxboot-m2" ]] || exit 92
   [[ ! -e "$TEST_ROOT/armed" ]] || exit 93
   grep -qx -- '-WindowServer' "$TEST_ROOT/allow" || exit 94
   exit "${SHUTDOWN_STATUS:-0}" ;;
 *) exit 98 ;;
esac
'''


class RecoveryScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.gpu = self.root / 'gpu'
        self.gpu.mkdir()
        (self.root / 'bin').mkdir()
        (self.root / 'recover.sh').write_text(SCRIPT)
        for name in ('id', 'nvram', 'sync', 'shutdown'):
            path = self.root / 'bin' / name
            path.write_text(MOCK)
            path.chmod(0o755)
        for name in ('phxboot-desktop-once', 'phxboot-m2'):
            (self.gpu / name).touch()
        (self.root / 'armed').touch()
        (self.root / 'allow').write_text('*\n')

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, **extra):
        env = {**os.environ, 'TEST_ROOT': str(self.root),
               'PATH': str(self.root / 'bin') + ':/usr/bin:/bin', **extra}
        result = subprocess.run(['/bin/bash', str(self.root / 'recover.sh')],
                                env=env, capture_output=True, text=True, timeout=5)
        return result.returncode, (self.root / 'calls').read_text(), (self.root / 'wake.log').read_text()

    def assert_stopped(self, **extra):
        code, calls, log = self.run_script(**extra)
        self.assertNotEqual(code, 0)
        self.assertNotIn('shutdown ', calls)
        self.assertIn('wake recovery failed:', log)
        return calls

    def test_disarms_and_flushes_before_requesting_one_normal_restart(self):
        code, calls, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(calls.count('shutdown -r now'), 1)
        self.assertLess(calls.index('nvram -d phxfb-boot'), calls.index('sync '))
        self.assertLess(calls.index('sync '), calls.index('shutdown '))
        self.assertNotIn('nvram phxfb-boot=1', calls)
        self.assertEqual((self.root / 'allow').stat().st_mode & 0o777, 0o644)
        self.assertEqual(list(self.root.glob('allow.wake.*')), [])

    def test_already_absent_arming_still_recovers(self):
        (self.root / 'armed').unlink()
        code, calls, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertNotIn('nvram -d ', calls)
        self.assertIn('shutdown -r now', calls)

    def test_cannot_persist_off_does_not_reboot(self):
        (self.gpu / 'phxboot-off').mkdir()
        self.assertNotIn('nvram ', self.assert_stopped())

    def test_cannot_remove_startup_request_does_not_reboot(self):
        (self.gpu / 'phxboot-desktop-once').unlink()
        (self.gpu / 'phxboot-desktop-once').mkdir()
        self.assertNotIn('nvram ', self.assert_stopped())

    def test_bad_allow_list_does_not_reboot(self):
        (self.root / 'allow').unlink()
        (self.root / 'allow').mkdir()
        self.assertNotIn('nvram ', self.assert_stopped())

    def test_delete_failure_does_not_reboot(self):
        self.assert_stopped(DELETE_FAIL='1')

    def test_arming_still_present_does_not_reboot(self):
        self.assert_stopped(DELETE_STICKY='1')

    def test_commit_failure_does_not_reboot(self):
        self.assert_stopped(COMMIT_STATUS='1')

    def test_flush_failure_does_not_reboot(self):
        self.assert_stopped(SYNC_STATUS='1')

    def test_restart_failure_is_reported(self):
        code, calls, log = self.run_script(SHUTDOWN_STATUS='1')
        self.assertEqual(code, 1)
        self.assertEqual(calls.count('shutdown -r now'), 1)
        self.assertIn('normal restart command failed', log)

    def test_nonroot_does_not_mutate_startup(self):
        self.assert_stopped(TEST_UID='501')
        self.assertFalse((self.gpu / 'phxboot-off').exists())


HARNESS = r'''
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
static int fake_system(const char *command);
#define system fake_system
#define main phxwaked_program_main
#include SOURCE_PATH
#undef system
#undef main
static int wake_status, recovery_status, wake_calls, recovery_calls;
static char events[64];
static int fake_panel(void) { const char *v = getenv("FAKE_PANEL"); return v && *v == '1'; }
static int fake_system(const char *command) {
    const size_t n = strlen(gScript);
    if (!strncmp(command, gScript, n) && command[n] == ' ') {
        /* the helper is told which notification it is answering */
        if (strcmp(command + n + 1, "wake") && strcmp(command + n + 1, "cancel")) abort();
        strncat(events, command[n + 1] == 'c' ? "c" : "w", sizeof events - strlen(events) - 1);
        wake_calls++; return wake_status;
    }
    if (!strcmp(command, gRecoveryScript)) { recovery_calls++; return recovery_status; }
    abort();
}
int main(int argc, char **argv) {
    if (argc != 4 && argc != 5) return 2;
    wake_status = atoi(argv[1]); recovery_status = atoi(argv[2]);
    gPanelOnGpu = fake_panel;
    /* argv[4]: one letter per callback, w = system has powered on, c = sleep called off */
    const char *seq = argc == 5 ? argv[4] : NULL;
    for (int i = 0; i < atoi(argv[3]); i++)
        power(NULL, 0, seq && seq[i] == 'c' ? kIOMessageSystemWillNotSleep : kIOMessageSystemHasPoweredOn, NULL);
    printf("%d %d %s\n", wake_calls, recovery_calls, events);
    return 0;
}
'''


class DaemonCallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        source = root / 'daemon.c'
        source.write_text(HARNESS.replace('SOURCE_PATH', json.dumps(str(ROOT / 'tools/phxwake/phxwaked.c'))))
        cls.binary = root / 'daemon-test'
        subprocess.run(['clang', '-Wall', '-Wextra', '-Werror', str(source),
                        '-framework', 'IOKit', '-framework', 'CoreFoundation', '-o', str(cls.binary)],
                       capture_output=True, text=True, check=True, timeout=30)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def invoke(self, status, recovery=0, callbacks=2, sequence=None, panel=False):
        extra = [sequence] if sequence else []
        result = subprocess.run([str(self.binary), str(status), str(recovery), str(callbacks), *extra],
                                env={**os.environ, 'FAKE_PANEL': '1' if panel else '0'},
                                capture_output=True, text=True, check=True, timeout=5)
        return result.stdout.strip(), result.stderr

    def test_success_does_not_recover_or_latch_failure(self):
        counts, _ = self.invoke(0)
        self.assertEqual(counts, '2 0 ww')

    def test_nonzero_exit_recovers_once_and_blocks_later_bringup(self):
        counts, log = self.invoke(42 << 8)
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('exited 42', log)
        self.assertIn('refusing another GPU bring-up', log)

    def test_signal_recovers_once(self):
        counts, log = self.invoke(15)
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('signal 15', log)

    def test_launch_or_wait_failure_recovers_once(self):
        counts, log = self.invoke(-1)
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('could not run/wait', log)

    def test_canceled_sleep_checks_the_gpu_state(self):
        # B-45: the helper decides from the driver's state; a canceled sleep must reach it too
        counts, log = self.invoke(0, callbacks=1, sequence='c')
        self.assertEqual(counts, '1 0 c')
        self.assertIn('sleep called off: checking the GPU state', log)

    def test_canceled_sleep_failure_recovers_once_and_blocks_later_wakes(self):
        counts, log = self.invoke(8 << 8, callbacks=3, sequence='cwc')
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('exited 8', log)
        self.assertEqual(log.count('refusing another GPU bring-up'), 2)

    def test_deferred_is_neither_success_nor_recovery(self):
        # exit 75: GPU held or unknown, desktop not on it -> logged, no restart, no latch
        counts, log = self.invoke(75 << 8, callbacks=2, sequence='cw')
        self.assertEqual(counts, '2 0 cw')
        self.assertEqual(log.count('recovery deferred'), 2)
        self.assertNotIn('refusing another GPU bring-up', log)

    def test_deferral_with_the_panel_on_the_gpu_is_a_failure(self):
        # a 75 from anything the helper ran must not skip recovery while the desktop needs the GPU (Codex)
        counts, log = self.invoke(75 << 8, callbacks=2, sequence='ww', panel=True)
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('panel is on PhxAMDFB: treating it as a failure', log)
        self.assertIn('refusing another GPU bring-up', log)

    def test_failed_recovery_is_logged_without_retry(self):
        counts, log = self.invoke(1 << 8, recovery=1 << 8)
        self.assertEqual(counts.split()[:2], ['1', '1'])
        self.assertIn('manual recovery required; no automatic retry', log)


if __name__ == '__main__':
    unittest.main()
