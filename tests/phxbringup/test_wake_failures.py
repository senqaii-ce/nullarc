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

MOCK = '''#!/bin/bash
name=${0##*/}
printf '%s %s\\n' "$name" "$*" >> "$TEST_ROOT/calls"
case "$name" in
 ioreg) [[ "${NO_ACCEL:-0}" == 1 ]] || echo NMXAccel ;;
 phxctl) echo "0x2004 ${GPU_STATUS:-0x00000000}" ;;
 sysctl)
   [[ "$*" == *"${FAIL_SETTING:-NOT_A_SETTING}"* ]] && exit 1
   echo 1 ;;
 killall) exit 0 ;;
esac
'''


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
exit "${BRINGUP_STATUS:-0}"
''')

    def tearDown(self):
        self.temp.cleanup()

    def run_script(self, **extra):
        env = {**os.environ, 'TEST_ROOT': str(self.root),
               'PATH': str(self.root / 'bin') + ':/usr/bin:/bin', **extra}
        result = subprocess.run(['/bin/bash', str(self.root / 'wake.sh')],
                                env=env, capture_output=True, text=True, timeout=5)
        calls = self.root / 'calls'
        return result.returncode, calls.read_text() if calls.exists() else '', (self.root / 'wake.log').read_text()

    def test_failure_after_matching_output_preserves_status_and_log(self):
        code, calls, log = self.run_script(BRINGUP_STATUS='42')
        self.assertEqual(code, 42)
        self.assertIn('unfiltered diagnostic', log)
        self.assertIn('leaving wake gates closed', log)
        self.assertNotIn('sysctl ', calls)
        self.assertNotIn('killall ', calls)
        self.assertNotIn('done in ', log)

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

    def test_kill_switch_never_touches_gpu(self):
        (self.gpu / 'phxboot-off').touch()
        code, calls, _ = self.run_script()
        self.assertEqual(code, 0)
        self.assertEqual(calls, '')

    def test_no_accelerator_never_starts_bringup(self):
        code, calls, _ = self.run_script(NO_ACCEL='1')
        self.assertEqual(code, 0)
        self.assertNotIn('full ', calls)
        self.assertNotIn('sysctl ', calls)

    def test_already_running_gpu_is_not_reinitialized(self):
        code, calls, _ = self.run_script(GPU_STATUS='0x00000001')
        self.assertEqual(code, 0)
        self.assertNotIn('full ', calls)
        self.assertNotIn('sysctl ', calls)


if __name__ == '__main__':
    unittest.main()
