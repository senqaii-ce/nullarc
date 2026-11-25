"""phxboot's everyday-desktop branch (orch-73), run for real against fake commands and an isolated filesystem."""
from pathlib import Path
import os, subprocess, tempfile, unittest

ROOT = Path(__file__).resolve().parents[2]
BOOT = 'CDDC64F5-B0D2-47BC-A773-02F464671C7A'
SCRIPT = (ROOT / 'tools/phxctl/phxboot.sh').read_text()
for old, new in (('READY=/Users/Shared/rx16-desktop-ready', 'READY="$TEST_ROOT/ready"'),
                 ('LOG=/var/log/phxboot.log; MARK=/var/db/phxboot.pending;',
                  'LOG="$TEST_ROOT/phxboot.log"; MARK="$TEST_ROOT/pending";'),
                 ('ALLOW=/Library/GPUBundles/nvmtl-allow.txt; DR=/Library/Logs/DiagnosticReports',
                  'ALLOW="$TEST_ROOT/allow"; DR="$TEST_ROOT/reports"'),
                 ('GUARD_MODE=/var/run/phxguard.mode; GUARD_READY=/var/run/phxguard.ready; '
                  'GUARD_ARMED=/var/db/phxguard.armed',
                  'GUARD_MODE="$TEST_ROOT/guard.mode"; GUARD_READY="$TEST_ROOT/guard.ready"; '
                  'GUARD_ARMED="$TEST_ROOT/guard.armed"'),
                 ('GUARD_JOURNAL=/var/db/phxguard.json', 'GUARD_JOURNAL="$TEST_ROOT/guard.json"')):
    assert SCRIPT.count(old) == 1, old
    SCRIPT = SCRIPT.replace(old, new)

MOCK = r'''#!/bin/bash
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> "$TEST_ROOT/calls"
case "$name" in
 ioreg)
   if [[ "$*" == *PhxAMDFB* ]]; then [[ "${NO_PANEL:-0}" != 1 ]] && echo PhxAMDFB
   elif [[ "$*" == *IOFramebuffer* ]]; then echo '<class IOFramebuffer>'
   elif [[ "$*" == *NMXAccel* ]]; then echo NMXAccel
   else echo '"phx-build" = '${BUILD:-63}; fi; exit 0 ;;
 sysctl)
   [[ "$*" == *"${FAIL_SETTING:-NOT_A_SETTING}"* ]] && exit 1
   # written values are remembered and read back (the profile read-back), one can be made to read back wrong
   if [[ "$1" == -w ]]; then kv=${2#debug.}; mkdir -p "$TEST_ROOT/sysctl.d"; echo "${kv#*=}" > "$TEST_ROOT/sysctl.d/${kv%%=*}"; exit 0; fi
   if [[ "$1" == -n && -f "$TEST_ROOT/sysctl.d/${2#debug.}" ]]; then
     [[ "${2#debug.}" == "${READBACK_WRONG:-none}" ]] && { echo 999; exit 0; }
     cat "$TEST_ROOT/sysctl.d/${2#debug.}"; exit 0
   fi
   case "$*" in
    '-n kern.bootsessionuuid') echo "${BOOT_ID}" ;;
    '-n debug.phx_wdt_state'|'-n debug.phx_ktext_on') echo 1 ;;
    '-n debug.phx_cc6') echo 0 ;;
    '-n debug.phx_'*) echo 0 ;;
    *) echo 1 ;;
   esac ;;
 launchctl)
   # the guard: reports ready for the mode phxboot asked for, unless told not to
   [[ "${GUARD:-ok}" == ok ]] || exit 0
   read -r boot mode < "$TEST_ROOT/guard.mode"; echo "$boot $mode ready" > "$TEST_ROOT/guard.ready" ;;
 nvram)
   if [[ "$*" == phxfb-boot ]]; then
     if [[ "${NVRAM_ARMED:-0}" == 1 && ( ! -e "$TEST_ROOT/nvram-cleared" || "${NVRAM_STUCK:-0}" == 1 ) ]]; then
       printf 'phxfb-boot\t1\n'; exit 0
     fi
     [[ "${NVRAM_UNCLEAR:-0}" == 1 ]] && { echo "nvram: Error getting variable - 'phxfb-boot': (iokit/common) general error"; exit 1; }
     echo "nvram: Error getting variable - 'phxfb-boot': (iokit/common) data was not found"; exit 1
   fi
   [[ "$*" == "-d phxfb-boot" ]] && touch "$TEST_ROOT/nvram-cleared"
   exit 0 ;;
 pgrep) [[ "$*" == *-qx* ]] || echo 203 ;;
 perl) exit 0 ;;
 sleep) [[ "$1" != 15 || "${LATE_REPORT:-0}" == 1 ]] ;;
 ls)
   n=0; [[ -f "$TEST_ROOT/ls-count" ]] && n=$(cat "$TEST_ROOT/ls-count")
   echo $((n+1)) > "$TEST_ROOT/ls-count"
   [[ "${NEW_REPORT:-0}" == 1 && "$n" -gt 0 ]] && echo WindowServer-new.ips
   exit 0 ;;
 *) exit 0 ;;
esac
'''


class DailyBootTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.r = Path(self.temp.name)
        self.g = self.r / 'gpu'
        (self.g / 'phxctl').mkdir(parents=True)
        (self.r / 'bin').mkdir()
        (self.r / 'reports').mkdir()
        for name in ('NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver', 'nvmtl/libvulkan.dylib',
                     'nvmtl/libvulkan_radeon.dylib', 'nvmtl/radeon_icd.json'):
            path = self.r / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')
        (self.r / 'run.sh').write_text(SCRIPT)
        for name in ('ioreg', 'sysctl', 'pgrep', 'sleep', 'ls', 'nvram', 'shutdown', 'sync', 'perl', 'launchctl'):
            p = self.r / 'bin' / name
            p.write_text(MOCK)
            p.chmod(0o755)
        for p in (self.g / 'full.sh', self.g / 'phxctl/mesboot'):
            p.write_text('#!/bin/bash\necho "GPU ' + p.name + ' $*" >> "$TEST_ROOT/calls"\n')
            p.chmod(0o755)
        (self.g / 'phxboot-off').touch()
        (self.g / 'phxfb-alias-off').touch()
        (self.g / 'phxboot-daily').touch()
        (self.g / 'phxboot-daily-profile').write_text((ROOT / 'tools/phxctl/phxboot-daily-profile').read_text())
        (self.g / 'phxboot-experiment').write_text('nvaccel_iop_async=0\n')     # a test file: never used daily

    def tearDown(self):
        self.temp.cleanup()

    TOKEN = 'CA5DD178-1A8F-431A-A906-9B92176AC1B9 0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0\n'

    def journal(self, armed=True, boot='CA5DD178-1A8F-431A-A906-9B92176AC1B9',
                prepared='0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0'):
        import json
        (self.r / 'guard.json').write_text(json.dumps({'boots': [
            {'boot': 'AAAAAAAA-0000-0000-0000-000000000000', 'ended': {'armed': True, 'prepared': 'old'}},
            {'boot': boot, 'ended': {'armed': armed, 'prepared': prepared}}]}, indent=1))

    def run_script(self, armed=True, token=TOKEN, record=TOKEN, journal=True, **extra):
        if armed:
            (self.g / 'phxboot-daily-next').write_text(token)
            if record is not None:
                (self.r / 'guard.armed').write_text(record)
            if journal:
                self.journal()
        env = {**os.environ, 'TEST_ROOT': str(self.r), 'PHX_GPU_DIR': str(self.g), 'BOOT_ID': BOOT,
               'PATH': str(self.r / 'bin') + ':/usr/bin:/bin', **extra}
        return subprocess.run(['/bin/bash', str(self.r / 'run.sh')], env=env, capture_output=True, text=True,
                              timeout=10)

    def calls(self):
        return (self.r / 'calls').read_text()

    def log(self):
        return (self.r / 'phxboot.log').read_text()

    def block(self):
        p = self.g / 'phxboot-daily-block'
        return p.read_text() if p.exists() else ''

    def test_daily_boot_takes_the_strict_path_with_the_profile(self):
        self.assertEqual(self.run_script().returncode, 0)
        c = self.calls()
        self.assertFalse((self.g / 'phxboot-daily-next').exists())       # consumed
        self.assertTrue((self.g / 'phxboot-off').exists())               # the kill switch stays
        self.assertIn('guard ready (daily)', self.log())
        self.assertLess(c.index('launchctl kickstart system/local.phxguard'), c.index('GPU full.sh'))
        self.assertLess(c.index('GPU mesboot layout'), c.index('launchctl kickstart'))
        for setting in ('debug.phx_pm_ms=250', 'debug.nvaccel_iop_async=1', 'debug.nvaccel_iop_sse=1',
                        'debug.nvaccel_iop_vsync=1', 'debug.nvaccel_surface_gpu_on=1', 'debug.phxfb_alias=0'):
            self.assertIn(setting, c)
        self.assertNotIn('nvaccel_iop_async=0', c)                       # the test experiment file is not read
        allow = [l for l in (self.r / 'allow').read_text().splitlines() if l and not l.startswith('#')]
        self.assertEqual(allow, ['!WindowServer', '!Terminal'])        # WindowServer and Terminal, armed only (orch-96)
        self.assertNotIn('nvram phxfb-boot=1', c)                        # phxboot never re-arms
        self.assertNotIn('perl', c)                                      # no time limit
        self.assertNotIn('shutdown', c)
        self.assertEqual(self.block(), '')
        self.assertIn('done ', self.log())
        self.assertIn('boot %s\n' % BOOT, self.log())
        self.assertFalse((self.r / 'guard.armed').exists())             # both halves consumed

    def test_arming_not_made_by_the_guard_stays_off(self):
        other = self.TOKEN.replace('0f1e', '9999')
        for token, record, block in ((self.TOKEN, other, False), (self.TOKEN, None, False), ('x\n', 'x\n', False),
                                     ('', '', False), (self.TOKEN, self.TOKEN, True)):
            with self.subTest(token=token, record=record, block=block):
                (self.r / 'calls').write_text('')
                if block:
                    (self.g / 'phxboot-daily-block').write_text('earlier\n')
                self.run_script(token=token, record=record, NO_PANEL='1')
                self.assertNotIn('GPU ', self.calls())
                self.assertIn('nvram -d phxfb-boot', self.calls())
                self.assertIn('request not valid', self.log())
                self.assertFalse((self.g / 'phxboot-daily-next').exists())
                self.assertFalse((self.r / 'guard.armed').exists())
                (self.g / 'phxboot-daily-block').unlink() if block else None

    def test_profile_must_be_exactly_e26(self):
        good = (ROOT / 'tools/phxctl/phxboot-daily-profile').read_text()
        for profile in ('phx_pm_ms=250\nnvaccel_iop_async=1\n',                     # incomplete
                        good + 'phxfb_alias=1\n',                                    # an extra setting
                        good + 'nvaccel_iop_sse=1\n',                                # a duplicate
                        good.replace('nvaccel_iop_sse=1', 'nvaccel_iop_sse=0')):      # a wrong value
            with self.subTest(profile=profile[-30:]):
                (self.r / 'calls').write_text('')
                (self.g / 'phxboot-daily-profile').write_text(profile)
                self.run_script(NO_PANEL='1')
                self.assertNotIn('GPU ', self.calls())                       # refused before any GPU work
                self.assertIn('exact E26 profile', self.log())
                self.assertIn('-WindowServer', (self.r / 'allow').read_text())

    def test_unverified_nvram_clear_reboots_once_not_in_a_loop(self):
        self.run_script(armed=False, NVRAM_ARMED='1', NVRAM_STUCK='1')
        self.assertIn('shutdown -r now', self.calls())
        self.assertIn('NVRAM phxfb-boot still answers', self.log())
        (self.r / 'calls').write_text('')
        self.run_script(armed=False, NVRAM_ARMED='1', NVRAM_STUCK='1')       # the same again: no second reboot
        self.assertNotIn('shutdown', self.calls())
        self.assertIn('NOT rebooting (no reboot loop)', self.log())
        (self.r / 'calls').write_text('')
        (self.r / 'nvram-cleared').unlink()
        self.run_script(armed=False, NVRAM_ARMED='1')                         # a verified clear resets it
        self.assertIn('shutdown -r now', self.calls())
        self.assertFalse((self.g / 'phxboot-unverified-reboot').exists())

    def test_guard_not_ready_means_no_gpu(self):
        self.run_script(GUARD='silent')
        c = self.calls()
        self.assertNotIn('GPU full.sh', c)
        self.assertIn('guard not ready', self.block())
        self.assertIn('shutdown -r now', c)                              # PhxAMDFB had the panel: back to GPU-off
        self.assertTrue((self.g / 'phxboot-off').exists())

    def test_request_without_daily_mode_or_profile_stays_off(self):
        for missing in ('phxboot-daily', 'phxboot-daily-profile'):
            with self.subTest(missing=missing):
                (self.g / missing).rename(self.r / missing)
                (self.r / 'calls').write_text('')
                self.run_script(NO_PANEL='1')
                self.assertNotIn('GPU ', self.calls())
                self.assertIn('nvram -d phxfb-boot', self.calls())
                self.assertFalse((self.g / 'phxboot-daily-next').exists())
                (self.r / missing).rename(self.g / missing)

    def test_windowserver_report_falls_back_and_blocks(self):
        self.run_script(NEW_REPORT='1')
        self.assertIn('shutdown -r now', self.calls())
        self.assertIn('WindowServer report', self.block())
        self.assertNotIn('nvram phxfb-boot=1', self.calls())

    def test_failed_profile_setting_falls_back_and_blocks(self):
        self.run_script(FAIL_SETTING='debug.nvaccel_iop_sse=1')
        self.assertIn('shutdown -r now', self.calls())
        self.assertIn('M2 failed', self.log())
        self.assertNotEqual(self.block(), '')

    def test_unfinished_previous_attempt_blocks(self):
        (self.r / 'pending').touch()
        self.run_script()
        self.assertNotIn('GPU ', self.calls())
        self.assertIn('previous attempt did not finish', self.block())

    def test_gpu_off_boot_starts_the_guard_after_the_release(self):
        self.assertEqual(self.run_script(armed=False, NO_PANEL='1').returncode, 0)
        c = self.calls()
        self.assertNotIn('GPU ', c)
        self.assertLess(c.index('sysctl -w debug.phxfb_hold=0'), c.index('launchctl kickstart'))
        self.assertIn('guard ready (off)', self.log())
        self.assertIn('NVRAM verified clear', self.log())
        self.assertNotIn('shutdown', c)

    def test_gpu_off_boot_without_daily_mode_has_no_guard(self):
        (self.g / 'phxboot-daily').unlink()
        self.run_script(armed=False, NO_PANEL='1')
        self.assertNotIn('launchctl', self.calls())

    def test_half_made_arming_reboots_once_into_the_firmware_framebuffer(self):
        # NVRAM armed but no request file (the guard died between its two writes, or anything else): PhxAMDFB took
        # the panel, which nobody arms: clear NVRAM and reboot; the next boot has neither, so no loop
        self.run_script(armed=False, NVRAM_ARMED='1')
        c = self.calls()
        self.assertIn('nvram -d phxfb-boot', c)
        self.assertIn('shutdown -r now', c)
        self.assertNotIn('GPU ', c)
        (self.r / 'calls').write_text('')
        self.run_script(armed=False, NO_PANEL='1')
        self.assertNotIn('shutdown', self.calls())

    def test_request_file_without_nvram_gives_a_gpu_off_boot(self):
        # the other half: the request file but no NVRAM arming, so PhxAMDFB did not take the panel
        self.run_script(NO_PANEL='1')
        self.assertNotIn('GPU full.sh', self.calls())
        self.assertFalse((self.g / 'phxboot-daily-next').exists())
        self.assertIn('PhxAMDFB not on the panel', self.block())

    def test_profile_value_that_does_not_hold_falls_back(self):
        for name in ('nvaccel_iop_sse', 'phxfb_alias'):
            with self.subTest(name=name):
                (self.r / 'calls').write_text('')
                for leftover in (self.g / 'phxboot-daily-block', self.r / 'pending'):
                    leftover.unlink() if leftover.exists() else None
                self.run_script(READBACK_WRONG=name)
                self.assertIn('did not hold' if name != 'phxfb_alias' else 'BAR copy path', self.log())
                self.assertIn('shutdown -r now', self.calls())
                self.assertNotIn('debug.phxagdc=1', self.calls()) if name == 'phxfb_alias' else None
                self.assertNotIn('sysctl -w debug.phxfb_hold=0', self.calls())    # the panel never released
                self.assertIn('M2 failed', self.log())

    def test_daily_mode_without_the_kill_switch_restores_it(self):
        (self.g / 'phxboot-off').unlink()
        self.assertEqual(self.run_script(armed=False, NO_PANEL='1').returncode, 0)
        self.assertTrue((self.g / 'phxboot-off').exists())
        self.assertIn('kill switch restored', self.log())
        self.assertNotIn('GPU ', self.calls())
        self.assertNotIn('nvram phxfb-boot=1', self.calls())                 # never the old re-arming path
        (self.g / 'phxboot-off').unlink()
        (self.r / 'calls').write_text('')
        self.assertEqual(self.run_script().returncode, 0)                     # a valid arming still works
        self.assertIn('guard ready (daily)', self.log())
        self.assertTrue((self.g / 'phxboot-off').exists())

    def test_tokens_must_match_the_journals_confirmed_arming(self):
        for case in ('prepared only', 'other token', 'other boot', 'no journal', 'garbage'):
            with self.subTest(case=case):
                (self.r / 'calls').write_text('')
                (self.g / 'phxboot-daily-next').write_text(self.TOKEN)
                (self.r / 'guard.armed').write_text(self.TOKEN)
                if case == 'prepared only':
                    self.journal(armed=False)
                elif case == 'other token':
                    self.journal(prepared='99999999-4b5a-6978-8796-a5b4c3d2e1f0')
                elif case == 'other boot':
                    self.journal(boot='FD3ABBBE-44E3-413A-B64F-4568064EBFD0')
                elif case == 'no journal':
                    (self.r / 'guard.json').unlink() if (self.r / 'guard.json').exists() else None
                else:
                    (self.r / 'guard.json').write_text('{"boots": [')
                self.run_script(armed=False, NO_PANEL='1')
                self.assertNotIn('GPU ', self.calls())
                self.assertIn('request not valid', self.log())
        (self.r / 'calls').write_text('')
        self.assertEqual(self.run_script().returncode, 0)            # all three agree: accelerated
        self.assertIn('guard ready (daily)', self.log())

    def test_unverified_nvram_clear_means_no_guard_this_boot(self):
        self.run_script(armed=False, NO_PANEL='1', NVRAM_ARMED='1', NVRAM_STUCK='1')
        self.assertNotIn('launchctl', self.calls())
        self.assertIn('no guard and no arming this boot', self.log())
        self.assertNotIn('NVRAM verified clear', self.log())
        self.assertEqual((self.g / 'phxboot-nvfail').read_text().split(), [BOOT])     # tied to this boot

    def test_unverified_nvram_clear_blocks_the_everyday_rearm(self):
        self.run_script(armed=False, NVRAM_ARMED='1', NVRAM_STUCK='1')
        self.assertIn('NVRAM phxfb-boot still answers', self.block())

    def test_unclear_nvram_answer_is_not_taken_as_absent(self):
        self.run_script(armed=False, NO_PANEL='1', NVRAM_UNCLEAR='1')
        self.assertIn('nvram -d phxfb-boot', self.calls())               # cleared, not skipped
        self.assertIn('NVRAM read unclear', self.block())

    def test_no_reboot_when_the_loop_marker_cannot_be_written(self):
        os.chmod(self.g, 0o555)                              # nothing can be created in the gpu directory
        try:
            self.run_script(armed=False, NVRAM_ARMED='1', NVRAM_STUCK='1')
        finally:
            os.chmod(self.g, 0o755)
        self.assertNotIn('shutdown', self.calls())
        self.assertIn('loop marker cannot be written: NOT rebooting', self.log())

    def test_one_shot_test_path_is_unchanged(self):
        (self.g / 'phxboot-desktop-once').touch()
        self.run_script(armed=False)
        c = self.calls()
        self.assertIn('debug.nvaccel_iop_sse=0', c)
        self.assertIn('debug.nvaccel_iop_async=0', c)                    # the experiment file, not the profile
        self.assertNotIn('launchctl', c)
        self.assertIn('perl', c)


if __name__ == '__main__':
    unittest.main()
