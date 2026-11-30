"""RX16 one-shot acceptance tests with fake launchd, NVRAM, clock and GPU."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import os
import select
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools/rx16-trial"
sys.path.insert(0, str(TOOLS))
import trial as app


class PowerCut(BaseException):
    pass


class FakeHost(app.Host):
    def __init__(self):
        self.jobs = dict.fromkeys((*app.LEGACY, app.BOOT, app.TIMER), False)
        self.active = set(app.LEGACY)
        self.sequence = 1
        self.seconds = 0
        self.nvram = False
        self.nvram_commands = []
        self.armed_count = 0
        self.panel = False
        self.hold = False
        self.accelerator = False
        self.restarts = 0
        self.writes = []
        self.timer_ack = True
        self.timer_active = False
        self.kills = 0
        self.frame = 0
        self.build = 34
        self.hang_ms = 3000
        self.uuid_mismatch = False
        self.log_fault = False
        self.perl_ready = True
        self.warden = False
        self.old_geometry = False
        self.stride = 10240
        self.fail_gpu = None
        self.interrupt_arm = False
        self.interrupt_change = None
        self.timeout_ack = False
        self.bad_ack = False
        self.early_open = False
        self.rolling = set()

    def boot(self):
        return f"11111111-2222-3333-4444-{self.sequence:012d}"

    def cold_boot(self, consume_arming=True):
        self.sequence += 1
        self.panel = self.hold = consume_arming and self.nvram
        if consume_arming:
            self.nvram = False
        self.timer_active = self.accelerator = False
        self.seconds = 0

    def now(self):
        return self.seconds

    def sleep(self, seconds):
        self.seconds += seconds

    def reports(self):
        return self.rolling

    @contextmanager
    def phase_watchdog(self):
        self.rolling.add("phase-watchdog-live")
        try:
            yield
        finally:
            self.rolling.remove("phase-watchdog-live")

    def command(self, *original, check=True, timeout=15, env=None):
        args = tuple(map(str, original))
        command, *values = args
        output, stderr, status = "", "", 0
        if command == app.LAUNCHCTL:
            action, dest = values[:2]
            job = dest.split("/")[-1]
            if action == "print-disabled":
                output = "disabled services = {\n" + "".join(
                    f' "{name}" => {"disabled" if disabled else "enabled"}\n'
                    for name, disabled in self.jobs.items()) + "}"
            elif action == "print":
                if job not in self.active:
                    status, stderr = 113, "Could not find service"
                elif job == app.TIMER and self.timer_active:
                    output = "pid = 123\n"
            elif action in ("disable", "enable"):
                self.jobs[job] = action == "disable"
                if self.interrupt_change == (action, job):
                    raise PowerCut
            elif action == "bootout":
                self.active.remove(job)
            elif action == "bootstrap":
                job = Path(values[2]).stem
                if self.jobs[job]:
                    raise AssertionError(f"bootstrapping disabled {job}")
                self.active.add(job)
                if self.interrupt_change == (action, job):
                    raise PowerCut
            elif action == "kickstart":
                if self.timer_ack:
                    self.timer_active = True
                    app.write_json(app.STATE / "timer-live.json", {"boot": self.boot()})
            elif action != "getenv":
                raise AssertionError(args)
        elif command == app.NVRAM:
            self.nvram_commands.append(values)
            request = values[0]
            if request == "phxfb-boot":
                if self.nvram is False:
                    status, stderr = 1, "phxfb-boot: data was not found"
                elif self.nvram is None:
                    status, stderr = 1, "permission denied"
                else:
                    output = "phxfb-boot\t1\n"
            elif values == ["-d", "phxfb-boot"]:
                if self.nvram is True:
                    self.nvram = False
                else:
                    status, stderr = 1, "phxfb-boot could not be deleted"
            elif request == "phxfb-boot=1":
                if self.interrupt_arm:
                    raise PowerCut
                self.nvram = True
                self.armed_count += 1
            elif request != "IONVRAM-FORCESYNCNOW-PROPERTY=phxfb":
                raise AssertionError(args)
        elif command == app.PGREP:
            if values[-1] == "WindowServer":
                output = "27\n"
            else:
                status = int(not (values[0] == "-f" and self.warden))
        elif command == app.SYSCTL:
            action, key = values
            if action == "-w":
                self.writes.append(key)
                if key == "debug.phxfb_hold=0":
                    self.hold = False
            elif key == "debug.phx_hang_kills":
                output = str(self.kills)
            elif key == "debug.phx_hang_ms":
                if self.hang_ms is None:
                    raise app.TrialError("missing phx_hang_ms")
                output = str(self.hang_ms)
            elif key == "debug.phxfb_hold":
                output = str(int(self.hold))
            elif key == "debug.nvaccel_iop_ok":
                self.frame += 10
                output = str(self.frame)
            else:
                raise AssertionError(args)
        elif command == app.IOREG:
            if values[2] == "PhxAMDFB" and self.panel:
                output = "PhxAMDFB" + (" IOFramebufferUserClient" if self.early_open else "")
            elif values[2] == "NMXAccel" and self.accelerator:
                output = "NMXAccel"
            elif values[2] == "PhxBringup":
                fields = {"phx-build": self.build, "phx-fb-mc-base": 0x8000000000,
                          "phx-fb-phys": 0x340000000, "phx-fb-size": 0x100000000,
                          "phx-fb-aper-phys": 0x440000000, "phx-fb-aper-len": 0x10000000}
                output = "\n".join(f'    "{k}" = {v}' for k, v in fields.items())
        elif command == "/usr/bin/perl":
            if not self.perl_ready:
                raise app.TrialError("Perl timer dependency unavailable")
        elif command == "/usr/bin/kmutil":
            expected = app.read_json(app.BASE / "manifest.json")["loaded_uuids"]
            if not self.uuid_mismatch:
                output = "\n".join(f"{name} {value}" for name, value in expected.items())
        elif command == "/usr/bin/log":
            if "TLB invalidation failed" in values[-1]:
                records = [{"bootUUID": self.boot(), "eventMessage": "VMID failed"}] if self.log_fault else []
            else:
                boot = "11111111-2222-3333-4444-000000000001" if self.old_geometry else self.boot()
                records = [{"bootUUID": boot, "eventMessage": message} for message in (
                    f"PhxFB: console: 2560x1600 row {self.stride} depth 32 at physical 0x440000000",
                    f"PhxFB: panel published: 2560x1600 row {self.stride} at 0x440000000 (vbl timer running)",
                )]
            output = "\n".join(json.dumps(record) for record in records)
        elif command == app.SHUTDOWN:
            if self.nvram is not False:
                raise AssertionError("reboot requested with possible NVRAM arming")
            self.restarts += 1
        elif command == str(app.BASE / "phxctl/mesboot") and values == ["layout"]:
            output = "VRAM MC=0x8000000000 physical=0x340000000 size=0x100000000 GART-root=0x342400000 default-page=0x342440000\n"
        elif command == "/bin/bash" or command.startswith(str(app.BASE)):
            stage = "psp" if command == "/bin/bash" else values[0]
            self.writes.append(stage)
            if stage == self.fail_gpu:
                raise app.TrialError(stage)
            if stage == "gart":
                if self.timeout_ack:
                    raise app.TrialError("ACK timeout")
                output = ("gart: ack17=0xffffffff ctx0=0x0\n" if self.bad_ack
                          else "gart: ack17=0x1 ctx0=0x0\n")
            if stage == "kiqsched":
                output = "adopt queue -> kr 0x0\nadopt gfx queue -> kr 0x0\n"
            if stage == "claim":
                self.accelerator = True
        else:
            raise AssertionError(args)
        if check and status:
            raise app.TrialError(stderr)
        return subprocess.CompletedProcess(args, status, output, stderr)


class TrialTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        runtime = (root / "Libraries/Metal",)
        mapping = patch.multiple(app, BASE=root / "pkg", STATE=root / "state", DAILY=root / "gpu",
                                 ALLOW=root / "Libraries/allow", JOBS=root / "jobs", RUNTIME=runtime,
                                 OBSOLETE=(root / "stale",), PYTHON=str(root / "python"))
        mapping.start()
        self.addCleanup(mapping.stop)
        permissions = patch.object(app, "secure", lambda path, directory=False: Path(path).stat())
        permissions.start()
        self.addCleanup(permissions.stop)
        flush = patch.object(os, "sync")
        flush.start()
        self.addCleanup(flush.stop)
        log = io.StringIO()
        redirect = redirect_stdout(log)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.log = log
        for path in (app.BASE, app.STATE, app.DAILY, app.JOBS, app.ALLOW.parent):
            path.mkdir()
        for marker in ("phxboot-off", "phxboot-daily-block", "phxboot-daily"):
            (app.DAILY / marker).write_text(marker)
        app.ALLOW.write_bytes(b"# original list\n")
        for job in app.LEGACY:
            (app.JOBS / (job + ".plist")).write_text(job)
        files = [*app.RUNTIME, Path(app.PYTHON), *(app.BASE / name for name in app.REQUIRED)]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(path.name)
        for job in (app.BOOT, app.TIMER):
            path = app.JOBS / (job + ".plist")
            config = app.plistlib.loads((TOOLS / path.name).read_bytes())
            config["ProgramArguments"][0] = app.PYTHON
            config["ProgramArguments"][-2] = str(app.BASE / "trial.py")
            path.write_bytes(app.plistlib.dumps(config))
            files.append(path)
        self.backup = root / "verified-backup.json"
        self.backup.write_text("checked EFI and rootfs backup inventory")
        identities = dict(zip(app.KEXTS, ("7b7d32ec-a848-4e92-b01a-a6579e2abb99", "b9b171a6-d64d-4ac5-abfc-e0e87db98daf")))
        app.write_json(app.BASE / "manifest.json", {
            "candidate_sha": app.CANDIDATE, "loaded_uuids": identities, "rollback_uuids": identities,
            "files": {str(path): {"target": str(path), "sha256": app.digest(path)} for path in files},
            "verified_backup": {"path": str(self.backup), "sha256": app.digest(self.backup)},
        })
        self.host = FakeHost()

    def trial(self):
        return app.Trial(self.host)

    def verified_off(self):
        self.trial().install()
        self.host.cold_boot()
        self.trial().run()
        self.assertEqual(self.host.writes, [])
        self.trial().verify_off()

    def armed(self):
        self.verified_off()
        self.trial().arm(490)
        self.trial().run()
        self.assertEqual(self.host.writes, [])
        self.host.cold_boot()

    def failed_before_writes(self):
        with self.assertRaises((app.TrialError, FileNotFoundError, ValueError)):
            self.trial().run()
        self.assertEqual(self.host.writes, [])
        self.assertFalse((app.STATE / "request.json").exists())
        self.assertEqual(app.ALLOW.read_bytes(), app.CLOSED)

    def assert_next_off(self):
        writes = list(self.host.writes)
        self.host.cold_boot()
        self.trial().run()
        self.assertFalse(self.host.panel)
        self.assertFalse(self.host.nvram)
        self.assertEqual(self.host.writes, writes)
        self.assertEqual(app.ALLOW.read_bytes(), app.CLOSED)
        for marker in ("phxboot-off", "phxboot-daily-block", "phxboot-daily"):
            self.assertEqual((app.DAILY / marker).read_text(), marker)

    def test_b34_success_and_controlled_timer_return(self):
        self.armed()
        self.trial().run()
        for phase in ("psp", "gart", "mes", "kiqsched", "claim"):
            self.assertIn(phase, self.host.writes)
        self.assertIn("phx_ktext_hits: unsupported", self.log.getvalue())
        self.assertIn("accelerated WindowServer=27", self.log.getvalue())
        self.assertEqual(self.host.rolling, set())
        self.trial().timer()
        self.trial().timer()
        self.assertEqual(self.host.restarts, 1)
        self.assertEqual(self.host.armed_count, 1)
        self.assert_next_off()

    def test_manifest_cannot_change_after_arming(self):
        self.armed()
        path = app.BASE / "manifest.json"
        path.write_text(path.read_text() + "\n")
        self.failed_before_writes()

    def test_wrong_loaded_uuid(self):
        self.armed()
        self.host.uuid_mismatch = True
        self.failed_before_writes()

    def test_wrong_build(self):
        self.armed()
        self.host.build = 63
        self.failed_before_writes()

    def test_missing_required_b34_counter(self):
        self.armed()
        self.host.hang_ms = None
        self.failed_before_writes()

    def test_isolation_requires_disabled_state_and_unloaded_jobs(self):
        self.armed()
        self.host.active.add(app.LEGACY[0])
        self.failed_before_writes()

    def test_could_reload_legacy_service(self):
        self.armed()
        self.host.jobs[app.LEGACY[0]] = False
        self.failed_before_writes()

    def test_stale_request_and_guard(self):
        self.armed()
        app.OBSOLETE[0].touch()
        self.failed_before_writes()

    def test_guard_process_alive(self):
        self.armed()
        self.host.warden = True
        self.failed_before_writes()

    def test_unverified_backup(self):
        self.armed()
        self.backup.unlink()
        self.failed_before_writes()

    def test_stride_overlaps_psp(self):
        self.armed()
        self.host.stride = 12000
        self.failed_before_writes()

    def test_correct_past_geometry_is_insufficient(self):
        self.armed()
        self.host.old_geometry = True
        self.failed_before_writes()

    def test_ambiguous_nvram_does_not_restart(self):
        self.armed()
        self.host.nvram = None
        self.failed_before_writes()
        self.assertEqual(self.host.restarts, 0)

    def test_missing_phase_timer_dependency(self):
        self.armed()
        self.host.perl_ready = False
        self.failed_before_writes()

    def test_missing_timer_ack(self):
        self.armed()
        self.host.timer_ack = False
        self.failed_before_writes()

    def test_concurrent_call_and_sigkill_after_first_gpu_write(self):
        self.armed()
        original = self.host.command
        read_end, write_end = os.pipe()
        child = os.fork()
        if child == 0:
            os.close(read_end)

            def pause_after_write(*args, **kwargs):
                result = original(*args, **kwargs)
                if args[0] == "/bin/bash":
                    os.write(write_end, b"1")
                    signal.pause()
                return result

            try:
                self.host.command = pause_after_write
                with self.trial().lock("launch.lock") as acquired:
                    if acquired:
                        self.trial().run()
            finally:
                os._exit(1)
        os.close(write_end)
        try:
            self.assertTrue(select.select([read_end], [], [], 5)[0], "child never reached first write")
            self.assertEqual(os.read(read_end, 1), b"1")
            self.assertTrue((app.STATE / "attempt.json").is_file())
            self.assertFalse((app.STATE / "request.json").exists())
            with self.trial().lock("launch.lock") as second:
                self.assertFalse(second)
        finally:
            os.close(read_end)
            os.kill(child, signal.SIGKILL)
            _, status = os.waitpid(child, 0)
        self.assertEqual(os.WTERMSIG(status), signal.SIGKILL)
        self.trial().run()
        self.assertEqual(self.host.writes, [])
        self.assert_next_off()

    def test_power_cut_after_request_before_nvram(self):
        self.verified_off()
        self.host.interrupt_arm = True
        with self.assertRaises(PowerCut):
            self.trial().arm(490)
        self.assertTrue((app.STATE / "request.json").exists())
        self.host.cold_boot()
        self.failed_before_writes()
        self.assertEqual(self.host.armed_count, 0)
        self.assert_next_off()

    def test_power_cut_before_any_gpu_start(self):
        self.armed()
        self.assertTrue(self.trial().consume())
        self.assert_next_off()
        self.assertEqual(self.host.writes, [])

    def test_psp_failure_never_reaches_gart(self):
        self.armed()
        self.host.fail_gpu = "psp"
        with self.assertRaises(app.TrialError):
            self.trial().run()
        self.assertEqual(self.host.writes, ["psp"])
        self.assertEqual(self.host.rolling, set())
        self.assert_next_off()

    def test_ack_timeout_stops_mes_and_cancels_phase_timer(self):
        self.armed()
        self.host.timeout_ack = True
        with self.assertRaises(app.TrialError):
            self.trial().run()
        self.assertEqual(self.host.writes, ["psp", "wreg", "wreg", "wreg", "gart"])
        self.assertEqual(self.host.rolling, set())
        self.assert_next_off()

    def test_all_ones_is_not_an_ack(self):
        self.armed()
        self.host.bad_ack = True
        with self.assertRaises(app.TrialError):
            self.trial().run()
        self.assertNotIn("mes", self.host.writes)
        self.assertEqual(self.host.rolling, set())

    def test_panel_opens_before_gart(self):
        self.armed()
        original = self.host.command

        def open_after_psp(*args, **kwargs):
            result = original(*args, **kwargs)
            if args[0] == "/bin/bash":
                self.host.early_open = True
            return result

        with patch.object(self.host, "command", open_after_psp), self.assertRaises(app.TrialError):
            self.trial().run()
        self.assertEqual(self.host.writes, ["psp"])
        self.assertEqual(self.host.rolling, set())
        self.assert_next_off()

    def test_counter_increase_stops_session(self):
        self.armed()
        self.host.counter = self.increment_kills_after_claim
        with self.assertRaisesRegex(app.TrialError, "counter increased"):
            self.trial().run()
        self.assertEqual(self.host.rolling, set())
        self.trial().timer()
        self.assertEqual(self.host.restarts, 1)
        self.assert_next_off()

    def increment_kills_after_claim(self, key):
        if key == "phx_hang_kills" and self.host.accelerator:
            return 1
        return app.Host.counter(self.host, key)

    def test_independent_eight_minute_readiness_timeout(self):
        self.armed()
        instance = self.trial()
        instance.consume()
        app.write_json(app.STATE / "timer.json", {"boot": self.host.boot(), "start": 0, "limit": 7800})
        instance.timer()
        self.assertEqual(self.host.now(), 480)
        self.assertEqual(self.host.restarts, 1)
        self.assert_next_off()

    def test_timer_returns_once_after_isolation_changes_mid_session(self):
        for change, evidence in (("block", "required legacy safety marker missing"),
                                 ("writer", "legacy launcher or shutdown is active")):
            with self.subTest(change=change):
                for path in app.STATE.iterdir():
                    path.unlink()
                self.host = FakeHost()
                (app.DAILY / "phxboot-daily-block").touch()
                self.armed()
                instance = self.trial()
                instance.consume()
                self.host.accelerator = True
                app.write_json(app.STATE / "timer.json", {"boot": self.host.boot(), "start": 0, "limit": 490})
                app.write_json(app.STATE / "session-ready.json", {"boot": self.host.boot(), "since": 5})
                sleep = self.host.sleep

                def change_during_session(seconds):
                    sleep(seconds)
                    if self.host.now() == 100:
                        if change == "block":
                            (app.DAILY / "phxboot-daily-block").unlink()
                        else:
                            self.host.warden = True

                with patch.object(self.host, "sleep", change_during_session):
                    instance.timer()
                    instance.timer()
                self.assertEqual(self.host.now(), 490)
                self.assertEqual(self.host.restarts, 1)
                self.assertIn(evidence, self.log.getvalue())
                self.host.cold_boot()
                self.assertTrue(self.host.gpu_off())
                self.assertEqual(self.host.armed_count, 1)

    def test_unconsumed_arming_deleted_on_aborted_startup(self):
        self.verified_off()
        self.trial().arm(490)
        self.host.cold_boot(consume_arming=False)
        self.assertTrue(self.host.nvram)
        self.failed_before_writes()
        self.assertEqual(self.host.nvram_commands[-4:-1], [
            ["-d", "phxfb-boot"], ["IONVRAM-FORCESYNCNOW-PROPERTY=phxfb"], ["phxfb-boot"],
        ])
        self.assertEqual(self.host.restarts, 0)
        self.assert_next_off()

    def test_return_deletes_remaining_arming_before_reboot(self):
        self.armed()
        instance = self.trial()
        instance.consume()
        self.host.nvram = True
        instance.reboot_once()
        instance.reboot_once()
        self.assertEqual(self.host.nvram_commands[-3:], [
            ["-d", "phxfb-boot"], ["IONVRAM-FORCESYNCNOW-PROPERTY=phxfb"], ["phxfb-boot"],
        ])
        self.assertEqual(self.host.restarts, 1)
        self.assert_next_off()

    def test_consumed_request_reports_unverified_gpu_off(self):
        self.armed()
        self.trial().consume()
        self.trial().run()
        self.assertIn("request already consumed; GPU-off state could not be verified", self.log.getvalue())
        self.assertEqual(self.host.writes, [])

    def test_first_stop_reason_is_preserved(self):
        self.trial().stop("panel lost")
        self.trial().stop("trial time limit")
        self.assertEqual(app.read_json(app.STATE / "stop.json")["reason"], "panel lost")

    def test_partial_install_and_restore_preserve_original_job_states(self):
        self.host.jobs[app.LEGACY[1]] = True
        self.host.active.remove(app.LEGACY[2])
        expected = {job: (self.host.jobs[job], job in self.host.active) for job in app.LEGACY}
        self.host.interrupt_change = ("disable", app.LEGACY[0])
        with self.assertRaises(PowerCut):
            self.trial().install()
        self.assertTrue((app.STATE / "rollback.json").exists())
        self.host.interrupt_change = None
        self.trial().install()
        self.host.cold_boot()
        self.trial().verify_off()
        self.host.interrupt_change = ("bootstrap", app.LEGACY[0])
        with self.assertRaises(PowerCut):
            self.trial().restore()
        self.assertFalse(self.host.loaded(app.BOOT))
        self.host.interrupt_change = None
        self.trial().restore()
        self.trial().restore()
        self.assertEqual({job: (self.host.jobs[job], job in self.host.active) for job in app.LEGACY}, expected)
        self.assertEqual(app.ALLOW.read_bytes(), b"# original list\n")
        self.assertFalse(self.host.nvram)
        self.assertEqual(self.host.writes, [])


if __name__ == "__main__":
    unittest.main()
