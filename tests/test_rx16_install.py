"""CPU-only exercise of the PR1 installer, its durable journal and Desktop receipt."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools/rx16-trial"
sys.path.insert(0, str(TOOLS))
import install_pr1 as app

NEXT = "BBBBBBBB-4444-5555-6666-777777777777"
OLD_BOOT = "CCCCCCCC-4444-5555-6666-777777777777"
INSTALL_BOOT = "AAAAAAAA-4444-5555-6666-777777777777"
ESP = "11111111-2222-3333-4444-555555555555"
DISK = {"uuid": "22222222-2222-3333-4444-555555555555",
        "group_uuid": "33333333-2222-3333-4444-555555555555",
        "store_uuid": "44444444-2222-3333-4444-555555555555"}
OLD_IDS = {name: prefix + "-4444-5555-6666-777777777777" for name, (_, _, prefix) in app.KEXTS.items()}
OLD_METAL = "2CA863F6-4444-5555-6666-777777777777"
DEPS = ["/usr/lib/libSystem.B.dylib"]
OLD_ALLOW = b"old Metal allow list"
HIDDEN = "MUST_NOT_APPEAR_IN_DESKTOP_RECEIPT"


class PowerCut(BaseException):
    pass


class FakeHost(app.Host):
    def __init__(self, root, efi):
        self.root = root
        self.efi = efi
        self.boot_uuid = INSTALL_BOOT
        self.armed = False
        self.gpu_active = False
        self.ac_power = True
        self.mount = None
        self.selected_mount = root
        self.loaded = dict(OLD_IDS)
        self.jobs = {name: {"loaded": name == app.backup.KARAKUTU, "disabled": False}
                     for name in (*app.TRIAL_JOBS, app.backup.KARAKUTU)}
        self.events = []
        self.arm_count = 0
        self.bad_readback = False
        self.faults = {}

    def at(self, path):
        return self.root / str(path).lstrip("/")

    def maybe_fail(self, location):
        error = self.faults.pop(location, None)
        if error:
            raise error

    def command(self, *args, **kwargs):
        if args == ("/usr/bin/pgrep", "-x", "shutdown"):
            return subprocess.CompletedProcess(args, 1, b"", b"")
        if args == (app.backup.LAUNCHCTL, "getenv", "NVMTL_ENABLE"):
            return subprocess.CompletedProcess(args, 0, b"", b"")
        if args == (app.backup.NV, "phxfb-boot"):
            return subprocess.CompletedProcess(args, 0, b"unknown" if self.bad_readback else b"phxfb-boot\t1", b"")
        raise AssertionError("unexpected native command")

    def current_boot(self):
        return self.boot_uuid

    def boot(self, expected):
        self.require_gpu_off(expected)
        app.require(not self.armed, "NVRAM arming absence was not confirmed")

    def require_gpu_off(self, expected):
        app.require(self.boot_uuid == expected and not self.gpu_active, "GPU-off test was not confirmed")

    def ac(self):
        app.require(self.ac_power, "AC power is not confirmed")

    def protections(self):
        pass

    def verify_clt(self):
        self.maybe_fail("clt")

    def disk_info(self, path):
        assert path == "/"
        return {"Internal": True, "MountPoint": "/", "APFSVolumeGroupID": DISK["group_uuid"]}

    def resolve_data(self, data_uuid):
        app.require(data_uuid == DISK["uuid"], "approved Data UUID was absent or ambiguous")
        return dict(DISK, esp_uuid=ESP, esp_device="disk7s1", mount=self.selected_mount)

    def esp_info(self, device, identity):
        app.require(device == "disk7s1" and identity == ESP, "EFI partition identity mismatch")
        return {"MountPoint": "" if self.mount is None else str(self.mount[0])}

    def esp_state(self, device, identity, point):
        self.esp_info(device, identity)
        return None if self.mount is None else (str(self.mount[0]), self.mount[1])

    def ismount(self, point):
        return self.mount is not None and point == self.mount[0]

    def readonly(self, point):
        return self.ismount(point) and self.mount[1]

    def mount_internal(self, device, identity, point, readonly):
        self.esp_info(device, identity)
        assert self.mount is None
        shutil.copytree(self.efi, point, symlinks=True, dirs_exist_ok=True)
        self.mount = (point, readonly)
        self.events.append("mount-ro" if readonly else "mount-rw")

    def detach_internal(self, device, identity, point):
        if self.mount is None:
            return
        require = app.require
        require(self.ismount(point), "wrong mount")
        if not self.mount[1]:
            self.maybe_fail("detach")
            shutil.rmtree(self.efi)
            shutil.copytree(point, self.efi, symlinks=True)
        for item in point.iterdir():
            app.remove(item)
        self.mount = None
        self.events.append("detach")

    def job(self, name):
        return dict(self.jobs[name])

    def recorder(self):
        info = self.job(app.backup.KARAKUTU)
        return dict(info, running=info["loaded"], watchdog_state=int(info["loaded"]))

    def recorder_isolated(self, watchdog):
        app.require(self.jobs[app.backup.KARAKUTU] == {"disabled": True, "loaded": False}, "recorder is not isolated")

    def stop_recorder(self):
        self.events.append("recorder")
        self.jobs[app.backup.KARAKUTU] = {"disabled": True, "loaded": False}

    def restore_job(self, name, saved):
        self.jobs[name] = dict(saved)

    def binary_uuid(self, path):
        return path.read_text().split()[0]

    def loaded_kexts(self, expected):
        app.require(expected == self.loaded, "loaded kext UUID mismatch")

    def kc_contents(self, path):
        return json.loads(path.read_text())

    def make_kc(self, path):
        self.events.append("kc")
        self.maybe_fail("kc")
        values = self.kc_contents(self.at(app.KC))
        values[app.ACCEL_ID] = self.binary_uuid(self.at(app.ACCEL / "Contents/MacOS/PhxAccel"))
        path.write_text(json.dumps(values))

    def lint(self, path):
        plistlib.loads(path.read_bytes())

    def verify_signature(self, path):
        if path.name == app.METAL.name:
            self.maybe_fail("signature")

    def sign(self, path):
        binary = path / app.DRIVER
        binary.write_bytes(binary.read_bytes() + b" signed")
        signature = path / "Contents/_CodeSignature/CodeResources"
        signature.parent.mkdir(exist_ok=True)
        signature.write_bytes(b"signed")

    def dependencies(self, path):
        return DEPS

    def sync(self):
        pass

    def copy(self, source, destination, flags=True):
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, destination, symlinks=True)
        else:
            shutil.copy2(source, destination, follow_symlinks=False)

    def copy_fat(self, source, destination):
        self.copy(source, destination)
        self.maybe_fail("efi")

    def run_trial(self, action, *args):
        self.events.append(action)
        state = self.at(app.STATE)
        if action == "install":
            (state / "rollback.json").write_text("{}")
            self.at(app.ALLOW).write_bytes(b"trial allow list")
            for element in app.TRIAL_JOBS:
                self.jobs[element] = {"disabled": False, "loaded": True}
            self.maybe_fail("services")
        elif action == "verify-off":
            (state / "verified.json").write_text("{}")
        elif action == "arm":
            assert args == ("7680",)
            assert not self.armed
            self.arm_count += 1
            self.armed = True
            (state / "request.json").write_text("{}")
        elif action == "deactivate":
            for element in app.TRIAL_JOBS:
                self.jobs[element] = {"disabled": True, "loaded": False}
            (state / "request.json").unlink(missing_ok=True)
        elif action == "restore":
            self.at(app.ALLOW).write_bytes(OLD_ALLOW)
        else:
            raise AssertionError("unexpected trial action")

    def cancel_arm(self):
        self.armed = False


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root = self.directory / "live"
        self.root.mkdir()
        self.efi = self.directory / "esp-device"
        self.source = self.directory / "candidate"
        self.source.mkdir()
        self.host = FakeHost(self.root, self.efi)
        self.owner = (os.getuid(), os.getgid())
        self.box = self.installer()
        for target in (app.DATA, app.BASE.parent, app.STATE.parent, app.BACKUP.parent):
            self.put_dir(self.at(target))
        self.at(app.BACKUP.parent).chmod(0o700)
        self.put(self.at(app.BACKUP.parent / ".backup.lock"), b"", mode=0o600)
        self.kext(self.efi / app.BRINGUP, "org.drip.PhxBringup", "PhxBringup", OLD_IDS["org.drip.PhxBringup"])
        self.kext(self.at(app.ACCEL), app.ACCEL_ID, "PhxAccel", OLD_IDS[app.ACCEL_ID])
        self.put(self.efi / app.EFI / "config.plist", plistlib.dumps({"Dummy": HIDDEN}))
        self.put(self.efi / "EFI/OC/unrelated", b"unchanged")
        self.put(self.at(app.KC), json.dumps({app.ACCEL_ID: OLD_IDS[app.ACCEL_ID],
                                             "com.apple.driver.AppleHDA": NEXT}).encode())
        self.put(self.at(app.METAL / app.DRIVER), OLD_METAL.encode() + b" old")
        self.put(self.at(app.METAL / "Contents/Info.plist"), plistlib.dumps({"Dummy": HIDDEN}))
        self.put(self.at(app.METAL / "Contents/_CodeSignature/CodeResources"), b"old-signed")
        self.put(self.at(app.METAL / "Contents/MacOS/libtranslator.dylib"), b"kept")
        vendor = self.at(Path(app.backup.PLUGIN_HOME) / "nvmtl")
        for name in ("libvulkan.1.dylib", "libvulkan_radeon.dylib", "radeon_icd.json", "nvrm610.conf"):
            self.put(vendor / name, b"preserved runtime")
        (vendor / "libvulkan.dylib").symlink_to("libvulkan.1.dylib")
        for link, target in zip(app.backup.LINKS, (self.at(app.METAL), vendor)):
            file = self.at(link)
            self.put_dir(file.parent)
            file.symlink_to(os.path.relpath(target, file.parent))
        self.put(self.at(app.ALLOW), OLD_ALLOW)
        for name in app.backup.PLISTS + app.backup.SCRIPTS + app.backup.DAILY_MARKERS[:2] + app.backup.KARAKUTU_MARKERS:
            self.put(self.at(name), b"baseline")
        self.put(self.at(app.PYTHON), b"runtime")
        self.populate_backup()
        self.populate_candidate()

    @staticmethod
    def put_dir(path):
        path.mkdir(parents=True, exist_ok=True)

    def put(self, path, data, mode=0o644):
        self.put_dir(path.parent)
        path.write_bytes(data)
        path.chmod(mode)

    def kext(self, path, name, exe, ident):
        self.put(path / "Contents/Info.plist", plistlib.dumps({"CFBundleIdentifier": name, "CFBundleExecutable": exe}))
        self.put(path / "Contents/MacOS" / exe, ident.encode() + b" kext", 0o755)

    def at(self, path):
        return self.host.at(path)

    def installer(self):
        return app.Installer(self.host, self.root, self.owner)

    def populate_backup(self):
        saved = self.at(app.BACKUP)
        saved.mkdir(mode=0o700)
        names = (app.ACCEL, app.KC, app.METAL, Path(app.backup.PLUGIN_HOME) / "nvmtl", app.ALLOW,
                 *map(Path, app.backup.LINKS + app.backup.PLISTS + app.backup.SCRIPTS))
        files = {}
        for path in names:
            source = self.at(path)
            target = saved / "rootfs" / str(path).lstrip("/")
            self.put_dir(target.parent)
            self.host.copy(source, target)
            files[str(path)] = app.backup.tree_inventory(source, include_flags=True)
        self.put_dir(saved / "EFI")
        self.host.copy(self.efi / app.EFI, saved / app.EFI)
        files[str(app.EFI)] = app.backup.tree_inventory(self.efi / app.EFI, include_flags=True)
        self.inventory = saved / app.backup.INVENTORY
        record = {"verified": True, "esp_detached": True, "boot_uuid": app.recovery.BACKUP_BOOT, "esp": "disk0s1",
                  "esp_disk_uuid": ESP, "files": files,
                  "karakutu": dict(self.host.recorder(), markers=dict.fromkeys(app.backup.KARAKUTU_MARKERS, True)),
                  "daily_markers": dict(zip(app.backup.DAILY_MARKERS, (True, True, False)))}
        self.put(self.inventory, json.dumps(record).encode(), 0o600)
        self.stack.enter_context(patch.object(app.recovery, "BACKUP_SHA", app.digest(self.inventory.read_bytes())))

    def populate_candidate(self):
        for name, (path, exe, _) in app.KEXTS.items():
            self.kext(self.source / path.name, name, exe, app.CANDIDATE_IDS[name])
        self.put(self.source / "PhxAccel.kext/Contents/_CodeSignature/CodeResources", b"signature")
        self.put(self.source / "NVMTLDriver", app.METAL_ID.encode() + b" candidate")
        for name in (*app.PINNED, *app.FW, *app.TOOLS):
            raw = (TOOLS / name).read_bytes() if (TOOLS / name).is_file() else b"candidate"
            self.put(self.source / name, raw)
        self.receipt_path = self.source / "receipt.json"
        self.receipt = {"candidate_sha": app.CANDIDATE, "launcher_sha": app.LAUNCHER,
                        "python_sha256": app.digest(self.at(app.PYTHON).read_bytes()),
                        "metal_dependencies": DEPS,
                        "files": {name: {"sha256": app.digest((self.source / name).read_bytes()),
                                         "size": (self.source / name).stat().st_size}
                                  for name in app.ASSETS}}
        self.stack.enter_context(patch.object(app.recovery, "CLT_SHA", self.receipt["python_sha256"]))
        self.stack.enter_context(patch.object(app, "METAL_DEPS", tuple(DEPS)))
        for name in ("PINNED", "BUILD_PINS"):
            self.stack.enter_context(patch.object(app, name, {
                key: self.receipt["files"][key]["sha256"] for key in getattr(app, name)}))
        self.put(self.receipt_path, json.dumps(self.receipt).encode())
        self.seal = app.digest(self.receipt_path.read_bytes())

    def execute(self, action="install"):
        return self.installer().execute(action, self.source, self.seal, DISK["uuid"], INSTALL_BOOT)

    def assert_ok(self, report):
        self.assertNotIn("error", report, report)

    def assert_old_set(self):
        self.assertEqual(self.host.binary_uuid(self.at(app.ACCEL / "Contents/MacOS/PhxAccel")), OLD_IDS[app.ACCEL_ID])
        self.assertEqual(self.host.kc_contents(self.at(app.KC))[app.ACCEL_ID], OLD_IDS[app.ACCEL_ID])
        self.assertEqual(self.host.binary_uuid(self.at(app.METAL / app.DRIVER)), OLD_METAL)
        self.assertEqual(self.host.binary_uuid(self.efi / app.BRINGUP / "Contents/MacOS/PhxBringup"),
                         OLD_IDS["org.drip.PhxBringup"])
        self.assertEqual((self.efi / "EFI/OC/unrelated").read_bytes(), b"unchanged")
        self.assertIsNone(self.host.mount)

    def test_wrong_inventory_backup_and_boot_have_no_install_writes(self):
        original_inventory = self.inventory.read_bytes()
        original_kc = self.at(app.BACKUP / "rootfs" / str(app.KC).lstrip("/"))
        original_kc_bytes = original_kc.read_bytes()
        for case in ("inventory", "backup", "boot"):
            with self.subTest(case=case):
                self.inventory.write_bytes(b"tampered" if case == "inventory" else original_inventory)
                original_kc.write_bytes(b"tampered" if case == "backup" else original_kc_bytes)
                self.host.boot_uuid = NEXT if case == "boot" else INSTALL_BOOT
                self.assertIn("error", self.execute())
                self.assertFalse(self.at(app.WORK).exists())
                self.assertFalse(self.at(app.BASE).exists())
                self.assertEqual(self.host.events, [])
                self.assert_old_set()

    def test_missing_or_unverifiable_metal_never_publishes_manifest_or_arms(self):
        (self.source / "NVMTLDriver").unlink()
        self.assertEqual(self.execute()["error_step"], "stage")
        self.assertFalse(self.at(app.BASE / "manifest.json").exists())
        self.assert_old_set()
        shutil.rmtree(self.at(app.WORK))
        self.put(self.source / "NVMTLDriver", app.METAL_ID.encode() + b" candidate")
        self.host.faults["signature"] = app.backup.BackupError("system command failed")
        self.assertEqual(self.execute()["error_step"], "stage")
        self.assertFalse(self.at(app.BASE / "manifest.json").exists())
        self.assertFalse(self.host.arm_count)
        self.assert_old_set()

    def test_live_metal_digest_mismatch_stops_before_manifest_and_services(self):
        original = app.Installer.install_package

        def corrupt_live(installer, *args):
            binary = self.at(app.METAL / app.DRIVER)
            binary.write_bytes(binary.read_bytes() + b" changed after publish")
            return original(installer, *args)

        with patch.object(app.Installer, "install_package", corrupt_live):
            result = self.execute()
        self.assertEqual(result["error"], "published Metal signature or binary differs")
        self.assertEqual(result["manifest"], app.EMPTY)
        self.assertNotIn("install", self.host.events)
        self.assertFalse(self.host.armed)
        self.assert_old_set()

    def test_install_verify_arm_once_return_and_restore(self):
        original = (self.efi / app.EFI / "config.plist").read_bytes()
        result = self.execute()
        self.assert_ok(result)
        self.assertEqual(result["state"], "kuruldu, GPU kapalı")
        self.assertEqual(result["esp"], "ayrıldı")
        manifest = json.loads((self.at(app.BASE / "manifest.json")).read_text())
        self.assertEqual(manifest["loaded_uuids"], app.CANDIDATE_IDS)
        self.assertEqual(manifest["rollback_uuids"], OLD_IDS)
        self.assertEqual(manifest["verified_backup"]["sha256"], app.recovery.BACKUP_SHA)
        self.assertEqual(manifest["files"][str(app.RUNTIME[1])]["sha256"],
                         app.digest(self.at(app.METAL / app.DRIVER).read_bytes()))
        self.assertIn(str(Path(app.backup.PLUGIN_HOME) / "nvmtl/nvrm610.conf"), manifest["files"])
        self.assertFalse(self.host.armed)
        self.assertIn("error", self.execute())
        self.assertIn("error", self.execute("verify-arm"))
        self.host.boot_uuid, self.host.loaded = NEXT, dict(app.CANDIDATE_IDS)
        self.assert_ok(self.execute("verify-arm"))
        self.assertIn("error", self.execute("verify-arm"))
        self.assertEqual(self.host.arm_count, 1)
        self.host.boot_uuid, self.host.armed = OLD_BOOT, False
        self.assert_ok(self.execute("revert"))
        self.assert_old_set()
        self.assertIn("error", self.execute("restore"))
        self.host.boot_uuid, self.host.loaded = "DDDDDDDD-4444-5555-6666-777777777777", dict(OLD_IDS)
        self.assert_ok(self.execute("restore"))
        self.assertEqual(self.at(app.ALLOW).read_bytes(), OLD_ALLOW)
        self.assertTrue(self.host.recorder()["running"])
        self.assertEqual((self.efi / app.EFI / "config.plist").read_bytes(), original)
        self.assertFalse(self.at(app.BASE).exists())
        self.assertTrue((self.at(app.WORK) / "trial-evidence").is_dir())

    def test_uncertain_arm_only_allows_cancellation_and_never_retries(self):
        self.assert_ok(self.execute())
        self.host.boot_uuid, self.host.loaded = NEXT, dict(app.CANDIDATE_IDS)
        self.host.bad_readback = True
        self.assertEqual(self.execute("verify-arm")["error_step"], "arm")
        self.assertIn("error", self.execute("verify-arm"))
        saved_inventory = self.inventory.read_bytes()
        self.inventory.write_bytes(b"unavailable backup must not block cancellation")
        self.assert_ok(self.execute("cancel-arm"))
        self.inventory.write_bytes(saved_inventory)
        self.assertFalse(self.host.armed)
        self.assertFalse(self.at(app.STATE / "request.json").exists())
        self.assertIn("error", self.execute("verify-arm"))
        self.assertEqual(self.host.arm_count, 1)

    def test_uncertain_arm_can_be_canceled_after_an_unexpected_gpu_off_boot(self):
        self.assert_ok(self.execute())
        self.host.boot_uuid, self.host.loaded = NEXT, dict(app.CANDIDATE_IDS)
        self.host.bad_readback = True
        self.assertEqual(self.execute("verify-arm")["error_step"], "arm")
        self.host.boot_uuid = OLD_BOOT
        self.host.gpu_active = True
        self.assertIn("error", self.execute("cancel-arm"))
        self.assertTrue(self.host.armed)
        self.host.gpu_active = False
        self.assert_ok(self.execute("cancel-arm"))
        self.assertFalse(self.host.armed)
        self.assertFalse(self.at(app.STATE / "request.json").exists())
        self.assertIn("error", self.execute("verify-arm"))
        self.assertEqual(self.host.arm_count, 1)

    def test_uncertain_arm_can_revert_after_reboot_and_attempt_consumption(self):
        self.assert_ok(self.execute())
        self.host.boot_uuid, self.host.loaded = NEXT, dict(app.CANDIDATE_IDS)
        self.host.bad_readback = True
        self.assertEqual(self.execute("verify-arm")["error_step"], "arm")
        self.host.boot_uuid, self.host.armed = OLD_BOOT, False
        os.rename(self.at(app.STATE / "request.json"), self.at(app.STATE / "attempt.json"))
        self.assertIn("error", self.execute("cancel-arm"))
        self.assert_ok(self.execute("revert"))
        self.assert_old_set()
        self.assertEqual(self.host.arm_count, 1)

    def test_foreign_efi_mount_after_service_isolation_does_not_block_data_rollback(self):
        foreign = self.directory / "externally mounted EFI"
        outside = (foreign, False)
        run_trial = self.host.run_trial

        def mount_elsewhere(action, *args):
            run_trial(action, *args)
            if action == "install":
                self.host.mount = outside

        with patch.object(self.host, "run_trial", side_effect=mount_elsewhere):
            result = self.execute()
        self.assertEqual(result["error_step"], "mount")
        self.assertEqual(result["esp"], "başka noktada bağlı")
        self.assertIn("eski dosyalar", result["rollback"])
        self.assertEqual(self.host.mount, outside)
        self.assertFalse(self.at(app.BASE).exists())
        self.assertEqual(self.at(app.ALLOW).read_bytes(), OLD_ALLOW)
        self.host.mount = None
        self.assert_old_set()

    def test_stage_failure_can_retry_after_untouched_journal_is_archived(self):
        self.host.faults["clt"] = app.backup.BackupError("Command Line Tools Python digest or mode differs")
        first = self.execute()
        self.assertEqual(first["error_step"], "stage")
        self.assertEqual(self.host.events, [])
        self.assert_old_set()
        self.assert_ok(self.execute())
        archive, = self.at(app.WORK).parent.glob(app.WORK.name + ".aborted-*")
        previous = json.loads((archive / "attempt/journal.json").read_text())
        self.assertEqual(previous["phase"], "preparing")
        self.assertEqual(previous["touched"], [])

    def test_efi_preflight_failure_can_retry_after_live_mismatch_is_resolved(self):
        file = self.efi / app.EFI / "config.plist"
        baseline = file.read_bytes()
        file.write_bytes(plistlib.dumps({"unexpected": True}))
        first = self.execute()
        self.assertEqual(first["error_step"], "efi-preflight")
        self.assertNotIn("recorder", self.host.events)
        self.assertIsNone(self.host.mount)
        file.write_bytes(baseline)
        self.assert_ok(self.execute())
        archive, = self.at(app.WORK).parent.glob(app.WORK.name + ".aborted-*")
        self.assertTrue((archive / "attempt/journal.json").is_file())

    def test_efi_verification_detects_changes_outside_candidate_kext(self):
        copy = self.host.copy_fat

        def outside_scope(source, destination):
            copy(source, destination)
            mount, _ = self.host.mount
            (mount / "EFI/OC/unrelated").write_bytes(b"changed outside approved path")
            (mount / ".fseventsd").mkdir()

        with patch.object(self.host, "copy_fat", side_effect=outside_scope):
            result = self.execute()
        self.assertEqual(result["error"], "EFI changed outside the approved PhxBringup scope")
        self.assertEqual(result["esp"], "ayrıldı")
        self.assertEqual((self.efi / "EFI/OC/unrelated").read_bytes(), b"changed outside approved path")
        self.assertTrue((self.efi / ".fseventsd").is_dir())
        self.assertFalse(self.host.armed)
        self.assertFalse(self.at(app.BASE).exists())

    def test_kc_efi_services_and_detach_failures_restore_old_set(self):
        for fault, step in (("kc", "kernel"), ("efi", "efi"), ("services", "services"), ("detach", "detach")):
            with self.subTest(fault=fault):
                self.host.faults[fault] = app.backup.BackupError("simulated failure")
                result = self.execute()
                self.assertEqual(result["error_step"], step, result)
                self.assertIn("eski dosyalar", result["rollback"], result)
                self.assert_old_set()
                self.assertFalse(self.at(app.BASE).exists())
                self.assertEqual(self.at(app.ALLOW).read_bytes(), OLD_ALLOW)
                self.assertTrue(self.host.recorder()["running"])
                shutil.rmtree(self.at(app.WORK))

    def test_kc_services_efi_and_detach_power_cuts_can_use_durable_rollback(self):
        for fault in ("kc", "services", "efi", "detach"):
            with self.subTest(fault=fault):
                self.host.faults[fault] = PowerCut()
                with self.assertRaises(PowerCut):
                    self.execute()
                journal = json.loads((self.at(app.WORK) / "journal.json").read_text())
                self.assertEqual(journal["phase"], "installing")
                self.assertIn("error", self.execute())
                self.assert_ok(self.execute("revert"))
                self.assert_old_set()
                self.assertFalse(self.at(app.BASE).exists())
                self.assertTrue(self.host.recorder()["running"])
                shutil.rmtree(self.at(app.WORK))

    def test_persistent_detach_failure_requires_recovery_before_boot(self):
        detach = self.host.detach_internal

        def fail_read_write_detach(*args):
            if self.host.mount is not None and not self.host.mount[1]:
                raise app.backup.BackupError("EFI detach could not be verified")
            return detach(*args)

        with patch.object(self.host, "detach_internal", side_effect=fail_read_write_detach):
            result = self.execute()
        self.assertEqual(result["error_step"], "detach")
        self.assertEqual(result["rollback"], "kurtarma gerekli")
        self.assertEqual(result["esp"], "ayrıldığı doğrulanmadı")
        self.assertIn("error", self.execute("verify-arm"))
        self.assertFalse(self.host.armed)
        self.assert_ok(self.execute("revert"))
        self.assert_old_set()

    def test_rollback_uses_verified_backup_if_retired_file_is_missing(self):
        self.assert_ok(self.execute())
        retired = app.Installer.sides(self.at(app.KC))[1]
        retired.unlink()
        self.assert_ok(self.execute("revert"))
        self.assert_old_set()

    def test_native_mount_detection_accepts_25g342_without_mounted_key(self):
        host = app.Host()
        point = self.directory / "mount point"
        info = {"DeviceIdentifier": "disk7s1", "ParentWholeDisk": "disk7", "DeviceNode": "/dev/disk7s1",
                "Content": "EFI", "Internal": True, "DiskUUID": ESP, "MountPoint": ""}
        with patch.object(host, "disk_info", return_value=info), patch.object(host, "ismount", return_value=False), \
                patch.object(host, "command") as command:
            command.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertIsNone(host.esp_state("disk7s1", ESP, point))
            info["MountPoint"] = str(point)
            command.return_value.stdout = f"/dev/disk7s1 on {point} (msdos, local, read-only, nobrowse)\n".encode()
            self.assertEqual(host.esp_state("disk7s1", ESP, point), (str(point), True))

    def test_installer_refuses_a_verified_backup_on_another_mounted_data_volume(self):
        other = self.directory / "other-tahoe"
        rollback = other / str(app.BACKUP.parent).lstrip("/")
        rollback.parent.mkdir(parents=True)
        shutil.copytree(self.at(app.BACKUP.parent), rollback, symlinks=True)
        self.host.selected_mount = other
        self.assertEqual(self.execute()["error"], "selected Data UUID does not belong to the running system")
        self.assertEqual(self.host.events, [])

    def test_exclusive_operator_lock_refuses_parallel_double_click(self):
        with self.box.lock():
            self.assertIn("error", self.execute())
        self.assertFalse(self.at(app.WORK).exists())
        self.assertEqual(self.host.arm_count, 0)

    def desktop(self, status, crash=False):
        home = self.directory / "home"
        desktop = home / "Desktop"
        self.put_dir(desktop)
        filename = desktop / "Kur-PR1.command"
        if not filename.exists():
            app.seal_button(self.receipt_path, "a" * 40, DISK["uuid"], INSTALL_BOOT, filename)
        for name in ("backup_pr1.py", "install_pr1.py", "revert_pr1.py"):
            self.put(desktop / name, (TOOLS / name).read_bytes())
        fake = self.directory / "osascript"
        fake_body = "#!/bin/bash\n/bin/cat <<'RESULT'\n" + status + "\nRESULT\n"
        self.put(fake, (fake_body + ("exit 1\n" if crash else "")).encode(), 0o755)
        fake_hash = self.directory / "shasum"
        self.put(fake_hash, (f"#!{sys.executable}\nimport hashlib, sys\n"
                             "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest(), ' -')\n").encode(), 0o755)
        script = filename.read_text().replace("/usr/bin/osascript", str(fake)).replace("/usr/bin/shasum", str(fake_hash))
        filename.write_text(script)
        completed = subprocess.run(["bash", filename], env={**os.environ, "HOME": str(home)},
                                   capture_output=True, text=True, check=not crash)
        if crash:
            self.assertNotEqual(completed.returncode, 0)
        result = desktop / "Kur-PR1-sonuc.txt"
        self.assertEqual(result.stat().st_uid, os.getuid())
        self.assertEqual(stat.S_IMODE(result.stat().st_mode), 0o600)
        self.assertFalse(list(desktop.glob(".Kur-PR1-sonuc.*")))
        text = result.read_text()
        self.assertEqual(text.rstrip(), completed.stdout.rstrip())
        self.assertNotIn(HIDDEN, text)
        self.assertIn("Aday commit: " + app.CANDIDATE, text)
        self.assertIn("Yardımcı commit: " + "a" * 40, text)
        self.assertRegex(text, r"Tarih \(UTC\): [0-9TZ:-]{20}")
        return text

    def test_desktop_publishes_cancellation_success_and_partial_failure_privately(self):
        canceled = self.desktop("APPROVAL_CANCELED")
        self.assertIn("Yerel onay iptal edildi.", canceled)
        self.assertIn("Envanter SHA-256: yok", canceled)
        self.host.faults["services"] = ValueError(HIDDEN)
        failed = self.execute()
        text = self.desktop(app.screen(failed))
        self.assertIn("Hata kategorisi: ValueError", text)
        self.assertIn("eski dosyalar", text)
        shutil.rmtree(self.at(app.WORK))
        success = self.execute()
        self.assert_ok(success)
        text = self.desktop(app.screen(success))
        self.assertIn("kuruldu, GPU kapalı", text)
        self.assertIn(success["manifest"], text)

    def test_desktop_reports_crashed_privileged_helper_as_uncertain(self):
        result = self.desktop(HIDDEN, crash=True)
        self.assertIn("Durum: belirsiz", result)
        self.assertIn("Operatör journal.json dosyasını kontrol etmeli.", result)
        self.assertNotIn("başlatılmadı", result)

    def test_seal_binds_clt_receipt_and_distinguishes_install_and_backup_boots(self):
        destination = self.directory / "Kur-PR1.command"
        with self.assertRaisesRegex(app.backup.BackupError, "fresh post-rehearsal"):
            app.seal_button(self.receipt_path, "a" * 40, DISK["uuid"], app.recovery.BACKUP_BOOT, destination)
        app.seal_button(self.receipt_path, "a" * 40, DISK["uuid"], INSTALL_BOOT, destination)
        template = destination.read_text()
        for expected in (str(app.recovery.CLT_REAL), app.recovery.CLT_SHA, app.recovery.CLT_PKG,
                         app.recovery.CLT_VERSION, INSTALL_BOOT, DISK["uuid"]):
            self.assertIn(expected, template)
        self.assertNotIn("__PINNED_CLT_LAUNCH__", template)
        subprocess.run(["bash", "-n", destination], check=True)

    def test_candidate_receipt_rejects_out_of_scope_asset_even_with_matching_digest(self):
        self.receipt["files"]["../untrusted"] = {"size": 3, "sha256": "a" * 64}
        raw = json.dumps(self.receipt).encode()
        self.put(self.receipt_path, raw)
        self.seal = app.digest(raw)
        self.assertEqual(self.execute()["error_step"], "candidate")
        self.assertEqual(self.host.events, [])


if __name__ == "__main__":
    unittest.main()
