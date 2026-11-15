"""Run the wake script with isolated paths and fake GPU/power commands."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get('PHX_WAKE_SCRIPT', ROOT / 'tools/phxwake/phxwake.sh')).read_text()
assert 'G=/Users/Shared/gpu;' in SOURCE
assert 'exec >>/var/log/phxwake.log 2>&1' in SOURCE
SCRIPT = SOURCE.replace('G=/Users/Shared/gpu;', 'G="$TEST_ROOT/gpu";')
SCRIPT = SCRIPT.replace('/var/log/phxwake.log', '"$TEST_ROOT/wake.log"')
SCRIPT = SCRIPT.replace('/usr/local/libexec/gpucg.sh', '"$TEST_ROOT/gpucg.sh"')

# debug.phx_gpu_state: 1 compute, 2 gfx, 4 sleeping, 8 held for re-adoption, 16 DMA unsafe, 64 valid.
HELD = 64 | 8 | 3        # what a hibernation wake leaves before the bring-up
RUNNING = 64 | 3

# phxctl prints exactly what the real tool prints: "0x02004: 0x........", and on a failed read
# "0x02004: (error) 0x00000000" with exit status 0.
MOCK = '''#!/bin/bash
name=${0##*/}
printf '%%s %%s\\n' "$name" "$*" >> "$TEST_ROOT/calls"
case "$name" in
 ioreg)
   cls=$2
   [[ "${IOREG_FAIL:-}" == "$cls" ]] && { echo "ioreg: query failed" >&2; exit 1; }
   case "$cls" in
    NMXAccel) [[ "${NO_ACCEL:-0}" == 1 ]] || echo "+-o NMXAccel" ;;
    PhxAMDFB) [[ "${NO_PANEL:-0}" == 1 ]] || echo "+-o PhxAMDFB" ;;
    PhxBringup) [[ "${NO_DRIVER:-0}" == 1 ]] || echo "+-o PhxBringup" ;;
   esac ;;
 phxctl)
   if [[ "$1" == regs ]]; then
     [[ "${PHXCTL_OPEN_FAIL:-0}" == 1 ]] && { echo "cannot open PhxBringup" >&2; exit 1; }
     [[ "${PHXCTL_READ_ERROR:-0}" == 1 ]] && { echo "0x02004: (error) 0x00000000"; exit 0; }
     echo "0x02004: ${GPU_STATUS-0x00000000}"
   else
     echo "smu ok"
   fi ;;
 sysctl)
   [[ "$*" == *"${FAIL_SETTING:-NOT_A_SETTING}"* ]] && exit 1
   if [[ "$*" == "-n debug.phx_gpu_state" ]]; then
     [[ "${NO_STATE:-0}" == 1 ]] && { echo "unknown oid" >&2; exit 1; }
     if [[ -e "$TEST_ROOT/adopted" ]]; then echo "${GPU_STATE_AFTER-%d}"; else echo "${GPU_STATE-%d}"; fi
     exit 0
   fi
   echo 1 ;;
 killall) exit 0 ;;
esac
''' % (RUNNING, HELD)


class WakeFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.gpu = self.root / 'gpu'
        (self.gpu / 'phxctl').mkdir(parents=True)
        (self.root / 'bin').mkdir()
        (self.root / 'wake.sh').write_text(SCRIPT)
        for name in ('ioreg', 'sysctl', 'killall'):
            path = self.root / 'bin' / name
            path.write_text(MOCK)
            path.chmod(0o755)
        path = self.gpu / 'phxctl/phxctl'
        path.write_text(MOCK)
        path.chmod(0o755)
        (self.gpu / 'full.sh').write_text('''#!/bin/bash
echo "full $*" >> "$TEST_ROOT/calls"
echo "${BRINGUP_OUTPUT:-adopt: requested}"
echo "unfiltered diagnostic" >&2
status=${BRINGUP_STATUS:-0}
[ "$status" -eq 0 ] && touch "$TEST_ROOT/adopted"
exit "$status"
''')

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, timeout=5, event='wake', **extra):
        env = {**os.environ, 'TEST_ROOT': str(self.root),
               'PATH': str(self.root / 'bin') + ':/usr/bin:/bin', **extra}
        result = subprocess.run(['/bin/bash', str(self.root / 'wake.sh'), *([event] if event else [])],
                                env=env, capture_output=True, text=True, timeout=timeout)
        calls = self.root / 'calls'
        return result.returncode, calls.read_text() if calls.exists() else '', (self.root / 'wake.log').read_text()

    def assertNoBringupOrGates(self, calls):
        self.assertNotIn('full ', calls)
        self.assertNotIn('sysctl -w', calls)

    # --- the bring-up path (hibernation wake: queues held, GPU in its power-on state)

    def test_failure_after_matching_output_preserves_status_and_log(self):
        code, calls, log = self.run_script(BRINGUP_STATUS='42')
        self.assertEqual(code, 20)
        self.assertIn('status 42', log)
        self.assertIn('unfiltered diagnostic', log)
        self.assertIn('leaving wake gates closed', log)
        self.assertNotIn('sysctl -w', calls)
        self.assertNotIn('killall ', calls)
        self.assertNotIn('done in ', log)

    def test_bringup_exit_75_is_not_a_deferral(self):
        # 75 is reserved for the helper's own "desktop not on the GPU" branch (Codex)
        code, calls, log = self.run_script(BRINGUP_STATUS='75')
        self.assertEqual(code, 20)
        self.assertNotIn('sysctl -w', calls)
        self.assertNotIn('deferred', log)

    def test_success_does_not_require_matching_output(self):
        code, calls, log = self.run_script(BRINGUP_OUTPUT='initialization complete')
        self.assertEqual(code, 0)
        self.assertIn('unfiltered diagnostic', log)
        self.assertLess(calls.index('full kiqsched'), calls.index('debug.phxfb_wake=1'))
        self.assertNotIn('killall ', calls)
        self.assertLess(calls.index('debug.phxfb_wake=1'), calls.index('debug.nvaccelfb=9'))
        self.assertIn('done in ', log)

    def test_framebuffer_failure_does_not_enable_accelerator(self):
        code, calls, log = self.run_script(FAIL_SETTING='debug.phxfb_wake=1')
        self.assertEqual(code, 1)
        self.assertNotIn('debug.nvaccelfb=9', calls)
        self.assertNotIn('done in ', log)

    def test_accelerator_failure_does_not_report_success(self):
        code, _, log = self.run_script(FAIL_SETTING='debug.nvaccelfb=9')
        self.assertEqual(code, 1)
        self.assertIn('accelerator wake failed', log)
        self.assertNotIn('done in ', log)

    def test_bringup_success_with_queues_still_held_keeps_gates_closed(self):
        code, calls, log = self.run_script(GPU_STATE_AFTER=str(HELD))
        self.assertEqual(code, 9)
        self.assertIn('full kiqsched', calls)
        self.assertNotIn('sysctl -w', calls)
        self.assertNotIn('done in ', log)

    def test_bringup_success_with_one_queue_keeps_gates_closed(self):
        code, calls, _ = self.run_script(GPU_STATE_AFTER=str(64 | 1))
        self.assertEqual(code, 9)
        self.assertNotIn('sysctl -w', calls)

    # --- desktop not on the GPU (no PhxAMDFB): never a restart; held/unknown is "deferred", not success

    def test_kill_switch_with_nothing_held_does_nothing(self):
        (self.gpu / 'phxboot-off').touch()
        code, calls, log = self.run_script(NO_PANEL='1', GPU_STATE=str(RUNNING))
        self.assertEqual(code, 0)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)
        self.assertIn('nothing to do', log)

    def test_held_test_gpu_is_deferred_not_success(self):
        (self.gpu / 'phxboot-off').touch()
        code, calls, log = self.run_script(NO_PANEL='1')
        self.assertEqual(code, 75)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)
        self.assertIn('recovery deferred', log)

    def test_dma_unsafe_off_panel_is_deferred_not_success(self):
        code, calls, log = self.run_script(NO_PANEL='1', GPU_STATE=str(RUNNING | 16))
        self.assertEqual(code, 75)
        self.assertNoBringupOrGates(calls)
        self.assertIn('DMA safety lost', log)

    def test_unknown_state_off_panel_is_deferred(self):
        code, calls, _ = self.run_script(NO_PANEL='1', NO_STATE='1')
        self.assertEqual(code, 75)
        self.assertNoBringupOrGates(calls)

    def test_driver_not_loaded_does_nothing(self):
        code, calls, _ = self.run_script(NO_PANEL='1', NO_STATE='1', NO_DRIVER='1', NO_ACCEL='1')
        self.assertEqual(code, 0)
        self.assertNoBringupOrGates(calls)

    def test_kill_switch_does_not_hide_a_desktop_on_the_gpu(self):
        # phxboot-off alone does not prove the desktop is off the GPU (Codex): the panel decides
        (self.gpu / 'phxboot-off').touch()
        code, calls, log = self.run_script()
        self.assertEqual(code, 0)
        self.assertIn('full kiqsched', calls)
        self.assertIn('done in ', log)

    def test_failed_ioreg_query_is_not_an_absent_device(self):
        for cls in ('PhxAMDFB', 'NMXAccel'):
            with self.subTest(cls=cls):
                (self.root / 'calls').unlink(missing_ok=True)
                code, calls, _ = self.run_script(IOREG_FAIL=cls)
                self.assertEqual(code, 2)
                self.assertNoBringupOrGates(calls)

    def test_panel_without_accelerator_fails(self):
        code, calls, _ = self.run_script(NO_ACCEL='1')
        self.assertEqual(code, 5)
        self.assertNoBringupOrGates(calls)

    # --- canceled sleep: never a bring-up

    def test_canceled_sleep_with_held_queues_fails_without_bringup(self):
        code, calls, log = self.run_script(event='cancel')
        self.assertEqual(code, 10)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)
        self.assertIn('canceled sleep', log)

    def test_canceled_sleep_with_nothing_held_does_nothing(self):
        code, calls, _ = self.run_script(event='cancel', GPU_STATE=str(RUNNING))
        self.assertEqual(code, 0)
        self.assertNoBringupOrGates(calls)

    def test_unknown_event_fails(self):
        code, calls, _ = self.run_script(event='resume')
        self.assertEqual(code, 2)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)

    def test_queues_not_held_is_not_reinitialized(self):
        code, calls, log = self.run_script(GPU_STATE=str(RUNNING))
        self.assertEqual(code, 0)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)
        self.assertIn('not held', log)

    # --- B-45 and unreadable state: never success

    def test_held_queues_on_a_powered_gpu_fail(self):
        code, calls, log = self.run_script(GPU_STATUS='0x00000001')
        self.assertEqual(code, 8)
        self.assertNoBringupOrGates(calls)
        self.assertIn('retained-state resume is not supported', log)

    def test_failed_register_read_is_not_a_running_gpu(self):
        code, calls, _ = self.run_script(PHXCTL_READ_ERROR='1')
        self.assertEqual(code, 7)
        self.assertNoBringupOrGates(calls)

    def test_unopenable_driver_is_not_a_running_gpu(self):
        code, calls, _ = self.run_script(PHXCTL_OPEN_FAIL='1')
        self.assertEqual(code, 7)
        self.assertNoBringupOrGates(calls)

    def test_malformed_register_output_fails(self):
        code, calls, _ = self.run_script(GPU_STATUS='')
        self.assertEqual(code, 7)
        self.assertNoBringupOrGates(calls)

    def test_missing_driver_state_fails(self):
        code, calls, _ = self.run_script(NO_STATE='1')
        self.assertEqual(code, 3)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)

    def test_invalid_driver_state_fails(self):
        for bad in ('abc', '', str(HELD & ~64)):
            with self.subTest(state=bad):
                (self.root / 'calls').unlink(missing_ok=True)
                (self.root / 'adopted').unlink(missing_ok=True)
                code, calls, _ = self.run_script(GPU_STATE=bad)
                self.assertEqual(code, 3)
                self.assertNoBringupOrGates(calls)

    def test_dma_unsafe_fails(self):
        code, calls, _ = self.run_script(GPU_STATE=str(HELD | 16))
        self.assertEqual(code, 6)
        self.assertNoBringupOrGates(calls)

    def test_accelerator_without_adopted_or_held_queues_fails(self):
        code, calls, _ = self.run_script(GPU_STATE='64')
        self.assertEqual(code, 5)
        self.assertNoBringupOrGates(calls)

    def test_driver_still_sleeping_fails_after_grace(self):
        code, calls, log = self.run_script(timeout=15, GPU_STATE=str(HELD | 4))
        self.assertEqual(code, 4)
        self.assertNotIn('phxctl ', calls)
        self.assertNoBringupOrGates(calls)
        self.assertIn('sleep drain', log)


if __name__ == '__main__':
    unittest.main()
