"""Run the actual boot script against fake commands and an isolated filesystem."""
from pathlib import Path
import os,signal,subprocess,tempfile,time,unittest
ROOT=Path(__file__).resolve().parents[2]
SCRIPT=(ROOT/'tools/phxctl/phxboot.sh').read_text()
SCRIPT=SCRIPT.replace('READY=/Users/Shared/rx16-desktop-ready','READY="$TEST_ROOT/ready"')
SCRIPT=SCRIPT.replace('LOG=/var/log/phxboot.log; MARK=/var/db/phxboot.pending;', 'LOG="$TEST_ROOT/phxboot.log"; MARK="$TEST_ROOT/pending";')
SCRIPT=SCRIPT.replace('ALLOW=/Library/GPUBundles/nvmtl-allow.txt; DR=/Library/Logs/DiagnosticReports', 'ALLOW="$TEST_ROOT/allow"; DR="$TEST_ROOT/reports"')
MOCK='''#!/bin/bash
name=${0##*/}
printf '%s %s\\n' "$name" "$*" >> "$TEST_ROOT/calls"
case "$name" in
 ioreg)
   if [[ "$*" == *PhxAMDFB* ]]; then [[ "${NO_PANEL:-0}" != 1 ]] && echo PhxAMDFB
   elif [[ "$*" == *IOFramebuffer* ]]; then echo '<class IOFramebuffer>'
   elif [[ "$*" == *NMXAccel* ]]; then echo NMXAccel
   else echo '\"phx-build\" = '${BUILD:-63}; fi; exit 0 ;;
 sysctl)
   [[ "$*" == *"${FAIL_SETTING:-NOT_A_SETTING}"* ]] && exit 1
   case "$*" in
    '-n debug.phx_wdt_state'|'-n debug.phx_ktext_on') echo 1 ;;
    '-n debug.phx_dma_unsafe') echo "${UNSAFE:-0}" ;;
    '-n debug.phx_cc6') echo "${C6:-0}" ;;
    '-n debug.phx_'*) echo 0 ;;
    *) echo 1 ;;
   esac ;;
 pgrep) [[ "$*" == *-qx* ]] || echo 203 ;;
 perl) [[ "${NO_TIMER:-0}" != 1 ]] ;;
 sleep) [[ "$1" != 15 || "${LATE_REPORT:-0}" == 1 ]] ;;
 ls)
   n=0; [[ -f "$TEST_ROOT/ls-count" ]] && n=$(cat "$TEST_ROOT/ls-count")
   echo $((n+1)) > "$TEST_ROOT/ls-count"
   [[ "${NEW_REPORT:-0}" == 1 && "$n" -gt 0 ]] && echo WindowServer-new.ips
   [[ "${LATE_REPORT:-0}" == 1 && "$n" -ge 19 ]] && echo WindowServer_new_userspace_watchdog_timeout.spin
   exit 0 ;;
 *) exit 0 ;;
esac
'''
class DesktopOnceTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.r=Path(self.temp.name)
  self.g=self.r/'gpu';(self.g/'phxctl').mkdir(parents=True);(self.r/'bin').mkdir();(self.r/'reports').mkdir()
  self.runtime = [self.r / name for name in (
      'NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver',
      'nvmtl/libvulkan.dylib', 'nvmtl/libvulkan_radeon.dylib', 'nvmtl/radeon_icd.json')]
  for path in self.runtime:
   path.parent.mkdir(parents=True,exist_ok=True)
   path.write_bytes(b'fixture')
  (self.r/'run.sh').write_text(SCRIPT)
  for name in ['ioreg','sysctl','pgrep','sleep','ls','nvram','shutdown','sync','perl']:
   p=self.r/'bin'/name;p.write_text(MOCK);p.chmod(0o755)
  for p in [self.g/'full.sh',self.g/'phxctl/mesboot']:
   p.write_text('#!/bin/bash\necho "GPU '+p.name+' $*" >> "$TEST_ROOT/calls"\n');p.chmod(0o755)
  (self.g/'phxboot-off').touch();(self.g/'phxboot-m2').touch()
 def tearDown(self):self.temp.cleanup()
 def run_script(self,once=True,**extra):
  if once:(self.g/'phxboot-desktop-once').touch()
  env={**os.environ,'TEST_ROOT':str(self.r),'PHX_GPU_DIR':str(self.g),'PATH':str(self.r/'bin')+':/usr/bin:/bin',**extra}
  return subprocess.run(['/bin/bash',str(self.r/'run.sh')],env=env,capture_output=True,text=True,timeout=5)
 def calls(self):return (self.r/'calls').read_text()
 def test_missing_display_runtime_stops_before_bringup(self):
  for path in self.runtime:
   with self.subTest(path=path):
    path.unlink();path.symlink_to('missing-after-update')
    self.run_script()
    self.assertNotIn('GPU full.sh',self.calls())
    self.assertIn(path.name,(self.r/'phxboot.log').read_text())
    path.unlink();path.write_bytes(b'fixture')
 def test_off_without_one_shot_does_not_touch_gpu(self):
  self.assertEqual(self.run_script(once=False).returncode,0)
  self.assertNotIn('GPU ',self.calls())
 def test_success_consumes_one_shot_keeps_off_and_never_rearms(self):
  self.assertEqual(self.run_script().returncode,0)
  self.assertFalse((self.g/'phxboot-desktop-once').exists());self.assertTrue((self.g/'phxboot-off').exists())
  self.assertIn('!WindowServer',(self.r/'allow').read_text());self.assertNotIn('*',(self.r/'allow').read_text())
  self.assertNotIn('Terminal',(self.r/'allow').read_text())       # a one-boot test stays WindowServer only (orch-96)
  self.assertIn('debug.nvaccel_iop_sse=0',self.calls());self.assertNotIn('nvram phxfb-boot=1',self.calls())
  first=self.calls().count('GPU ');self.run_script(once=False);self.assertEqual(self.calls().count('GPU '),first)
  self.assertIn('-WindowServer',(self.r/'allow').read_text())
 def test_alias_off_selects_the_bar_before_the_pipe_is_armed(self):
  (self.g/'phxfb-alias-off').touch()
  self.assertEqual(self.run_script().returncode,0)
  c=self.calls();self.assertLess(c.index('debug.phxfb_alias=0'),c.index('debug.nvaccelfb=1'))
  self.assertIn('scan-out copy path: BAR',(self.r/'phxboot.log').read_text())
 def test_without_alias_off_the_copy_path_is_left_alone(self):
  self.assertEqual(self.run_script().returncode,0)
  self.assertNotIn('phxfb_alias',self.calls())
 def test_failed_alias_setting_falls_back(self):
  (self.g/'phxfb-alias-off').touch()
  self.run_script(FAIL_SETTING='debug.phxfb_alias=0')
  self.assertIn('shutdown -r now',self.calls());self.assertNotIn('debug.nvaccelfb=1',self.calls())
 def test_experiment_settings_are_applied_before_the_allow_list(self):
  (self.g/'phxboot-experiment').write_text('# E8\nnvaccel_iop_async=0\n\nphxagdc=0\n')
  self.assertEqual(self.run_script().returncode,0)
  c=self.calls()
  self.assertLess(c.index('debug.nvaccel_iop_async=0'),c.index('debug.phxagdc=0'))
  self.assertLess(c.index('debug.phxagdc=1'),c.index('debug.phxagdc=0'))   # the experiment overrides the default
  self.assertIn('experiment: debug.nvaccel_iop_async=0',(self.r/'phxboot.log').read_text())
 def test_gfx_clock_ceiling_experiment_is_applied(self):
  (self.g/'phxboot-experiment').write_text('phx_pm_mode=1\nphx_pm_gfx_max=1200\n')
  self.assertEqual(self.run_script().returncode,0)
  c=self.calls()
  self.assertIn('debug.phx_pm_mode=1',c);self.assertIn('debug.phx_pm_gfx_max=1200',c)
 def test_last_experiment_line_without_newline_is_applied(self):
  (self.g/'phxboot-experiment').write_text('nvaccel_iop_async=0')
  self.assertEqual(self.run_script().returncode,0)
  self.assertIn('debug.nvaccel_iop_async=0',self.calls())
 def test_unknown_experiment_setting_falls_back(self):
  (self.g/'phxboot-experiment').write_text('kern.securelevel=0\n')
  self.run_script()
  self.assertIn('shutdown -r now',self.calls());self.assertNotIn('kern.securelevel',self.calls())
 def test_non_numeric_experiment_value_falls_back(self):
  (self.g/'phxboot-experiment').write_text('nvaccel_iop_async=0;reboot\n')
  self.run_script()
  self.assertIn('shutdown -r now',self.calls());self.assertNotIn('nvaccel_iop_async=0;',self.calls())
 def test_experiment_file_ignored_without_one_shot(self):
  (self.g/'phxboot-experiment').write_text('nvaccel_iop_async=0\n')
  self.run_script(once=False)
  self.assertNotIn('nvaccel_iop_async',self.calls())
 def test_pending_previous_attempt_fails_closed(self):
  (self.r/'pending').touch();self.run_script()
  self.assertNotIn('GPU ',self.calls());self.assertIn('nvram -d phxfb-boot',self.calls())
  self.assertTrue((self.g/'phxboot-off').exists());self.assertFalse((self.g/'phxboot-desktop-once').exists())
 def test_missing_panel_clears_arming_and_does_not_initialize(self):
  self.assertEqual(self.run_script(NO_PANEL='1').returncode,1)
  self.assertNotIn('GPU ',self.calls());self.assertIn('nvram -d phxfb-boot',self.calls())
 def test_failed_display_setting_disables_test(self):
  self.run_script(FAIL_SETTING='debug.nvaccel_iop=1')
  self.assertIn('shutdown -r now',self.calls());self.assertNotIn('debug.nvaccelfb=3',self.calls())
  self.assertIn('-WindowServer',(self.r/'allow').read_text());self.assertNotIn('nvram phxfb-boot=1',self.calls())
 def test_unsafe_boot_never_initializes(self):
  self.run_script(UNSAFE='1')
  self.assertIn('GPU mesboot layout',self.calls());self.assertNotIn('GPU full.sh',self.calls())
  self.assertIn('shutdown -r now',self.calls());self.assertIn('-WindowServer',(self.r/'allow').read_text())
 def test_missing_boot_guard_never_initializes(self):
  self.run_script(C6='1')
  self.assertNotIn('GPU full.sh',self.calls());self.assertIn('shutdown -r now',self.calls())
 def test_wrong_build_never_opens_gpu_client(self):
  self.run_script(BUILD='59')
  self.assertNotIn('GPU ',self.calls());self.assertIn('shutdown -r now',self.calls())
 def test_first_windowserver_report_falls_back(self):
  self.run_script(NEW_REPORT='1')
  self.assertIn('shutdown -r now',self.calls());self.assertIn('-WindowServer',(self.r/'allow').read_text())
  self.assertTrue((self.g/'phxboot-off').exists());self.assertNotIn('nvram phxfb-boot=1',self.calls())
 def test_later_watchdog_spin_report_also_falls_back(self):
  self.run_script(LATE_REPORT='1')
  self.assertIn('shutdown -r now',self.calls());self.assertIn('-WindowServer',(self.r/'allow').read_text())
  self.assertNotIn('nvram phxfb-boot=1',self.calls())
 def test_time_limit_is_armed_before_any_gpu_operation(self):
  self.assertEqual(self.run_script().returncode,0)
  c=self.calls();self.assertLess(c.index('perl '),c.index('GPU '));self.assertIn(' 2400 480 ',c[c.index('perl '):c.index('GPU ')])
  self.assertIn('time limit armed',(self.r/'phxboot.log').read_text())
 def test_no_time_limit_means_no_gpu(self):
  self.run_script(NO_TIMER='1')
  self.assertNotIn('GPU ',self.calls());self.assertIn('shutdown -r now',self.calls())
 def test_no_time_limit_outside_a_one_shot(self):
  self.run_script(once=False)
  self.assertNotIn('perl ',self.calls())
 def real_timer(self,ready,script=lambda s:s):
  (self.r/'bin/perl').unlink()               # the real perl
  (self.r/'run.sh').write_text(script(SCRIPT.replace('ONCE_LIMIT=2400; READY_LIMIT=480','ONCE_LIMIT=6; READY_LIMIT=2')))
  (self.r/'ready').write_text('stale: from an earlier run')
  (self.g/'phxboot-desktop-once').touch()
  env={**os.environ,'TEST_ROOT':str(self.r),'PHX_GPU_DIR':str(self.g),'PATH':str(self.r/'bin')+':/usr/bin:/bin'}
  p=subprocess.Popen(['/bin/bash',str(self.r/'run.sh')],env=env,start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  code=p.wait(timeout=9);begun=time.time()
  if ready:(self.r/'ready').touch()
  try:os.killpg(p.pid,signal.SIGKILL)        # what launchd does when the job exits
  except (ProcessLookupError,PermissionError):pass
  return code,begun
 def rebooted_after(self,begun,limit=12):
  while time.time()<begun+limit and 'shutdown -r now' not in self.calls():time.sleep(0.1)
  self.assertIn('shutdown -r now',self.calls())
  time.sleep(0.3)
  return time.time()-0.3-begun
 def test_without_a_ready_owner_it_reboots_early(self):
  code,begun=self.real_timer(False)
  self.assertEqual(code,0);self.assertLess(self.rebooted_after(begun),4)
 def test_with_a_ready_owner_it_runs_to_the_limit(self):
  code,begun=self.real_timer(True)
  self.assertEqual(code,0);self.assertGreater(self.rebooted_after(begun),3.5)
 def test_no_gpu_before_the_timer_answers(self):
  self.real_timer(False,lambda s:s.replace('my $s = setsid();','my $s = -1;'))
  self.assertNotIn('GPU ',self.calls());self.assertIn('shutdown -r now',self.calls())
if __name__=='__main__':unittest.main()
