"""PR 1 backup with real temporary files and fake macOS disk and boot commands."""
import hashlib
import json
import os
from pathlib import Path
import re
from unittest.mock import call, patch
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / "tools/rx16-trial"
sys.path.insert(0, str(TOOLS))
import backup_pr1 as app

BOOT = "ADA99E49-4CE1-447C-B65A-B6A3F3F66F4C"
ESP_UUID = "11111111-2222-3333-4444-555555555555"
STORE_UUID = "77777777-8888-9999-AAAA-BBBBBBBBBBBB"
SECRET = "EXAMPLE_SENSITIVE_VALUE_NEVER_PRINT"


class FakeHost(app.Host):
    def __init__(self, root):
        self.root = root
        self.commands = []
        self.mountpoint = None
        self.reported_mountpoint = None
        self.report_after_mount = None
        self.omit_mountpoint = False
        self.stale_after_unmount = 0
        self.keep_private_mount = False
        self.private_mount_after_unmount = None
        self.table_read_only = True
        self.panel = False
        self.armed = False
        self.read_only = True
        self.physical_store = app.STORE
        self.boot_uuid = BOOT
        self.unmount_failures = set()
        self.mount_error = False
        self.fsck_status = 0
        self.corrupt = None

    def command(self, *args, check=True, timeout=30):
        args = tuple(map(str, args))
        self.commands.append(args)
        program, *terms = args
        status, output, error = 0, b"", b""
        if program == app.SYSCTL:
            output = (self.boot_uuid if terms[-1] == "kern.bootsessionuuid" else "1").encode()
        elif program == app.IOREG:
            if terms[2] == "IONDRVFramebuffer" or (terms[2] == "PhxAMDFB" and self.panel):
                output = b"matching service"
        elif program == app.NV:
            if terms != ["phxfb-boot"]:
                raise AssertionError("NVRAM write requested")
            if not self.armed:
                status, error = 1, b"Error getting variable - 'phxfb-boot': data was not found"
        elif program == app.LAUNCHCTL:
            if terms == ["print-disabled", "system"]:
                output = b'disabled services = { "com.rx16.karakutu" => enabled }'
            elif terms == ["print", "system/com.rx16.karakutu"]:
                output = b"state = running\npid = 12"
            else:
                raise AssertionError("launchd mutation requested")
        elif program == app.DISKUTIL:
            action = terms[0]
            if action == "info":
                esp_info = {"DeviceIdentifier": app.ESP, "ParentWholeDisk": app.WHOLE, "DeviceNode": "/dev/disk0s1",
                            "Content": "EFI", "Internal": True, "DiskUUID": ESP_UUID}
                if not self.omit_mountpoint:
                    reported = str(self.mountpoint or "") if self.reported_mountpoint is None else self.reported_mountpoint
                    esp_info["MountPoint"] = reported
                    if terms[-1] == app.ESP and self.mountpoint is None and self.stale_after_unmount > 0 and reported:
                        self.stale_after_unmount -= 1
                        if self.stale_after_unmount == 0:
                            self.reported_mountpoint = None
                output = plistlib.dumps({
                    "/": {"MountPoint": "/", "APFSContainerReference": "disk3"},
                    app.STORE: {"DeviceIdentifier": app.STORE, "ParentWholeDisk": app.WHOLE,
                                "Content": "Apple_APFS", "APFSContainerReference": "disk3", "DiskUUID": STORE_UUID},
                    app.ESP: esp_info,
                }[terms[-1]])
            elif terms == ["apfs", "list", "-plist", "disk3"]:
                output = plistlib.dumps({"Containers": [{"ContainerReference": "disk3", "PhysicalStores": [
                    {"DeviceIdentifier": self.physical_store, "DiskUUID": STORE_UUID}]}]})
            else:
                raise AssertionError("unapproved disk operation")
        elif program == app.FSCK_MSDOS:
            if terms != ["-q", "/dev/disk0s1"]:
                raise AssertionError("only the quick ESP check is allowed")
            status = self.fsck_status
        elif program == app.MOUNT and not terms:
            output = b"/dev/disk3s3s1 on / (apfs, sealed, local, read-only)\n"
            output += b"/dev/disk0s10 on /Volumes/Other (msdos, local)\n"
            if self.mountpoint is not None:
                flags = "msdos, local, read-only, nobrowse" if self.table_read_only else "msdos, local"
                output += f"/dev/disk0s1 on {self.mountpoint} ({flags})\n".encode()
        elif program == app.MOUNT:
            if terms[:-1] != ["-t", "msdos", "-o", "rdonly,nobrowse", "/dev/disk0s1"]:
                raise AssertionError("mount must be read-only, isolated and restricted to the ESP")
            self.mountpoint = Path(terms[-1])
            self.reported_mountpoint = self.report_after_mount
            shutil.copytree(self.root / "esp-fixture", self.mountpoint, dirs_exist_ok=True, symlinks=True)
            status = int(self.mount_error)
        elif program == app.UMOUNT:
            if terms[:-1] not in ([], ["-f"]) or Path(terms[-1]) != self.mountpoint:
                raise AssertionError("unmount outside helper's private mountpoint")
            force = "-f" in terms
            if force in self.unmount_failures:
                status = 1
            else:
                shutil.rmtree(self.mountpoint / "EFI")
                if self.stale_after_unmount:
                    self.reported_mountpoint = str(self.mountpoint)
                if self.keep_private_mount:
                    self.private_mount_after_unmount = self.mountpoint
                self.mountpoint = None
        elif program == "/bin/cp":
            result = super().command(*args, check=check, timeout=timeout)
            if self.corrupt and args[-2].endswith("/OCT-SLEEP"):
                copied = Path(args[-1])
                if self.corrupt == "bytes":
                    (copied / "config.plist").write_text("corrupt bytes")
                elif self.corrupt == "mode":
                    (copied / "config.plist").chmod(0o700)
                elif self.corrupt == "link":
                    (copied / "kext-link").unlink()
                    (copied / "kext-link").symlink_to("different-target")
            return result
        else:
            raise AssertionError(f"unexpected command {program}")
        if check and status:
            raise app.BackupError(f"{Path(program).name} returned {status}")
        return subprocess.CompletedProcess(args, status, output, error)

    def ismount(self, point):
        return point in (self.mountpoint, self.private_mount_after_unmount)

    def readonly(self, point):
        return self.read_only

    def sync(self):
        pass


class BackupTest(unittest.TestCase):
    def setUp(self):
        waiting = patch.object(app, "sleep")
        self.wait_for_mount_refresh = waiting.start()
        self.addCleanup(waiting.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "private/var/root").mkdir(parents=True)
        for path in app.REQUIRED:
            target = self.root / path.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            if path in app.LINKS:
                to = self.root / app.PLUGIN_HOME.lstrip("/") / target.name
                target.symlink_to(os.path.relpath(to, target.parent))
            elif path.endswith((".bundle", ".kext", "/nvmtl", "/gpu")):
                target.mkdir()
                (target / "opaque").write_text(SECRET)
            else:
                target.write_text(SECRET)
        marker = self.root / app.KARAKUTU_MARKERS[0].lstrip("/")
        marker.parent.mkdir(parents=True)
        marker.touch()
        self.efi = self.root / "esp-fixture/EFI/OCT-SLEEP"
        self.efi.mkdir(parents=True)
        (self.efi / "config.plist").write_text(SECRET)
        (self.efi / "kext-link").symlink_to(self.root / "outside-backup-scope")
        for sibling in ("OC", "BOOT", "limine"):
            (self.efi.parent / sibling).mkdir()
            (self.efi.parent / sibling / "not-copied.txt").touch()
        self.host = FakeHost(self.root)
        self.backup = app.Backup(self.host, self.root, (os.getuid(), os.getgid()))

    def failure(self, detached=True):
        record, digest = self.backup.collect(BOOT)
        self.assertFalse(record["verified"])
        self.assertIsNone(digest)
        self.assertEqual(record["esp_detached"], detached)
        self.assertFalse((self.backup.rollback / f"PR1-{BOOT[:8]}").exists())
        pending, = self.backup.rollback.glob(f".PR1-{BOOT[:8]}.pending-*")
        self.assertFalse(json.loads((pending / app.INVENTORY).read_text())["verified"])
        if detached:
            self.assertIsNone(self.host.mountpoint)
        return record

    def test_verified_backup_scope_and_private_inventory(self):
        record, digest = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        self.assertTrue(record["esp_detached"])
        self.assertIsNone(self.host.mountpoint)
        target = self.backup.rollback / f"PR1-{BOOT[:8]}"
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual((target / app.INVENTORY).stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in (target / "EFI").iterdir()), ["OCT-SLEEP"])
        self.assertTrue((target / "EFI/OCT-SLEEP/kext-link").is_symlink())
        self.assertTrue((target / "rootfs/Library/GPUBundles/nvmtl").is_symlink())
        self.assertEqual(set(record["files"]), {*app.REQUIRED, "EFI/OCT-SLEEP", app.KARAKUTU_MARKERS[0]})
        self.assertEqual(record["karakutu"]["markers"], dict(zip(app.KARAKUTU_MARKERS, (True, False))))
        self.assertEqual((record["karakutu"]["loaded"], record["karakutu"]["disabled"], record["karakutu"]["running"]),
                         (True, False, True))
        self.assertIn("script_sha256", record["karakutu"])
        self.assertIn("plist_sha256", record["karakutu"])
        self.assertEqual(len(record["restore_order"]), 5)
        config = record["files"]["EFI/OCT-SLEEP"]["config.plist"]
        self.assertEqual(config["sha256"], hashlib.sha256(SECRET.encode()).hexdigest())
        self.assertEqual(digest, hashlib.sha256((target / app.INVENTORY).read_bytes()).hexdigest())
        self.assertEqual(app.screen(record, digest), f"Yedek doğrulandı. EFI bölümü ayrıldı.\nSHA-256: {digest}")
        self.assertNotIn(SECRET, (target / app.INVENTORY).read_text())
        self.assertNotIn(SECRET, app.screen(record, digest))
        copy_calls = [call for call in self.host.commands if call[0] == "/bin/cp"]
        self.assertTrue(all(not any(name in call[2].split("/") for name in ("OC", "BOOT", "limine"))
                            for call in copy_calls))

    def test_wrong_boot_or_active_gpu_never_mounts(self):
        for boot, panel, armed in (("11111111-1111-1111-1111-111111111111", False, False),
                                   (BOOT, True, False), (BOOT, False, True)):
            with self.subTest(boot=boot, panel=panel, armed=armed):
                self.host.boot_uuid, self.host.panel, self.host.armed = boot, panel, armed
                with self.assertRaises(app.BackupError):
                    self.backup.collect(BOOT)
                self.assertFalse(self.backup.rollback.exists())
        self.assertFalse(any(call[0] == app.DISKUTIL for call in self.host.commands))

    def test_wrong_physical_store_refuses_mount(self):
        self.host.physical_store = "disk1s2"
        record = self.failure(detached=None)
        self.assertEqual(app.screen(record, None), "Yedek doğrulanamadı. EFI bölümü bağlanmadı.")
        self.assertFalse(any(call[0] in (app.MOUNT, app.FSCK_MSDOS) for call in self.host.commands))

    def test_already_mounted_esp_is_neither_copied_nor_unmounted(self):
        self.host.mountpoint = self.root / "foreign mount (old)"
        self.failure(detached=False)
        self.assertFalse(any(call[0] in (app.FSCK_MSDOS, app.UMOUNT)
                             or (call[0] == app.MOUNT and len(call) > 1) for call in self.host.commands))

    def test_25g342_accepts_empty_mountpoint_without_mounted_key(self):
        info = self.host.disk_info(app.ESP)
        self.assertEqual(info["MountPoint"], "")
        self.assertNotIn("Mounted", info)
        record, _ = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        self.assertTrue(record["esp_detached"])

    def test_kernel_table_can_verify_our_mount_with_missing_mountpoint(self):
        self.host.omit_mountpoint = True
        record, _ = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        self.assertTrue(record["esp_detached"])

    def test_kernel_only_preexisting_mount_is_never_touched(self):
        self.host.mountpoint = self.root / "foreign mount"
        self.host.reported_mountpoint = ""
        self.failure(detached=False)
        self.assertFalse(any(call[0] in (app.UMOUNT, app.FSCK_MSDOS, "/bin/cp")
                             or (call[0] == app.MOUNT and len(call) > 1) for call in self.host.commands))

    def test_reported_mount_without_kernel_entry_refuses_disk_actions(self):
        self.host.reported_mountpoint = "/Volumes/EFI"
        record = self.failure(detached=False)
        self.assertIn("disagrees", record["error"])
        self.assertFalse(any(call[0] in (app.UMOUNT, app.FSCK_MSDOS, "/bin/cp")
                             or (call[0] == app.MOUNT and len(call) > 1) for call in self.host.commands))

    def test_conflicting_mountpoints_after_mount_refuse_copy_and_detach(self):
        self.host.report_after_mount = "/Volumes/Foreign EFI"
        record = self.failure(detached=False)
        self.assertIn("disagrees", record["error"])
        self.assertFalse(any(call[0] in ("/bin/cp", app.UMOUNT) for call in self.host.commands))

    def test_writable_kernel_mount_refuses_even_when_statvfs_is_readonly(self):
        self.host.table_read_only = False
        self.failure()
        self.assertFalse(any(call[0] == "/bin/cp" for call in self.host.commands))

    def test_dirty_esp_aborts_without_mount_or_repair(self):
        self.host.fsck_status = 8
        record = self.failure()
        disk_actions = [call for call in self.host.commands if call[0] in (app.MOUNT, app.FSCK_MSDOS) and len(call) > 1]
        self.assertEqual(disk_actions, [("/sbin/fsck_msdos", "-q", "/dev/disk0s1")])
        self.assertFalse(any(call[:2] in ((app.DISKUTIL, "mount"), (app.DISKUTIL, "unmount"))
                             or call[0] == "/bin/cp" for call in self.host.commands))
        self.assertEqual(app.screen(record, None),
                         "Yedek alınmadı: EFI bölümü temiz kapatılmamış. Batuhan’a bildirin.")

    def test_clean_esp_mounts_directly_after_quick_check(self):
        record, _ = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        check, mount = [call for call in self.host.commands if call[0] in (app.MOUNT, app.FSCK_MSDOS) and len(call) > 1]
        self.assertEqual(check, ("/sbin/fsck_msdos", "-q", "/dev/disk0s1"))
        point = Path(mount[-1])
        self.assertEqual(point.name, ".esp")
        self.assertEqual(point.parent.parent, self.backup.rollback)
        self.assertEqual(mount, ("/sbin/mount", "-t", "msdos", "-o", "rdonly,nobrowse", "/dev/disk0s1", str(point)))
        self.assertFalse(any(call[:2] == (app.DISKUTIL, "mount") for call in self.host.commands))

    def test_unexpected_copy_error_is_recorded_after_detach(self):
        with patch.object(self.host, "copy", side_effect=TypeError(SECRET)):
            record = self.failure()
        self.assertEqual(record["error"], "TypeError")
        self.assertNotIn(SECRET, json.dumps(record))

    def test_writable_mount_refused_and_detached(self):
        self.host.read_only = False
        self.failure()
        self.assertFalse(any(call[0] == "/bin/cp" for call in self.host.commands))

    def test_failed_mount_still_detaches_a_partial_mount(self):
        self.host.mount_error = True
        self.host.unmount_failures = {False}
        self.failure()
        self.assertTrue(any(call[:2] == (app.UMOUNT, "-f") for call in self.host.commands))

    def test_copy_mismatch_marks_failure_and_unmounts(self):
        for corruption in ("bytes", "mode", "link"):
            with self.subTest(corruption=corruption):
                self.host.corrupt = corruption
                record = self.failure()
                self.assertEqual(app.screen(record, None), "Yedek doğrulanamadı. EFI bölümü ayrıldı.")
                for attempt in self.backup.rollback.glob(f".PR1-{BOOT[:8]}.pending-*"):
                    shutil.rmtree(attempt)

    def test_failed_detach_never_publishes_a_verified_inventory(self):
        self.host.unmount_failures = {False, True}
        record = self.failure(detached=False)
        self.assertIn("EFI bölümünün ayrıldığını doğrulayamadık", app.screen(record, None))

    def test_stale_mountpoint_after_unmount_prevents_verified_backup(self):
        self.host.stale_after_unmount = -1
        record = self.failure(detached=False)
        self.assertIsNone(self.host.mountpoint)
        self.assertIn("disagrees", record["error"])
        self.assertEqual(sum(call[0] == app.UMOUNT for call in self.host.commands), 1)

    def test_delayed_mountpoint_clear_allows_verified_backup(self):
        self.host.stale_after_unmount = 5
        record, digest = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        self.assertTrue(record["esp_detached"])
        self.assertIsNotNone(digest)
        self.assertEqual(self.wait_for_mount_refresh.call_args_list, [call(1)] * 5)
        self.assertEqual(sum(args[0] == app.UMOUNT for args in self.host.commands), 1)

    def test_private_mountpoint_still_mounted_prevents_verified_backup(self):
        self.host.keep_private_mount = True
        record = self.failure(detached=False)
        self.assertIn("EFI bölümünün ayrıldığını doğrulayamadık", app.screen(record, None))
        self.assertEqual(sum(args[0] == app.UMOUNT for args in self.host.commands), 1)

    def test_private_mountpoint_must_be_a_mount_before_copy(self):
        with patch.object(self.host, "ismount", return_value=False):
            self.failure()
        self.assertFalse(any(args[0] == "/bin/cp" for args in self.host.commands))

    def test_efi_scope_cannot_be_redirected_through_a_symlink(self):
        shutil.rmtree(self.efi)
        self.efi.symlink_to(self.root / "other")
        self.failure()
        self.assertFalse(any(call[0] == "/bin/cp" for call in self.host.commands))

    def test_prior_pending_attempt_does_not_prevent_new_verified_backup(self):
        self.host.fsck_status = 8
        self.failure()
        pending, = self.backup.rollback.glob(f".PR1-{BOOT[:8]}.pending-*")
        prior = (pending / app.INVENTORY).read_bytes()
        self.host.fsck_status = 0
        record, digest = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        self.assertIsNotNone(digest)
        self.assertEqual((pending / app.INVENTORY).read_bytes(), prior)

    def test_second_run_does_not_overwrite_the_verified_backup(self):
        self.backup.collect(BOOT)
        target = self.backup.rollback / f"PR1-{BOOT[:8]}" / app.INVENTORY
        original = target.read_bytes()
        with self.assertRaisesRegex(app.BackupError, "already exists"):
            self.backup.collect(BOOT)
        self.assertEqual(target.read_bytes(), original)

    def test_desktop_launcher_pins_payload_boot_and_requests_local_approval(self):
        launcher = TOOLS / "Yedekle-PR1.command"
        script = launcher.read_text()
        digest = hashlib.sha256((TOOLS / "backup_pr1.py").read_bytes().rstrip(b"\n")).hexdigest()
        self.assertIn(f"PAYLOAD_SHA256='{digest}'", script)
        self.assertIn(f"BOOT_UUID='{BOOT}'", script)
        self.assertIn("do shell script shellCommand with administrator privileges", script)
        self.assertIn("quoted form of (item 1 of argv)", script)
        self.assertTrue(os.access(launcher, os.X_OK))
        subprocess.run(["bash", "-n", launcher], check=True)

    def test_desktop_result_records_status_digest_and_timestamp_without_elevation(self):
        home = self.root / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)
        launcher = desktop / "Yedekle-PR1.command"
        fake_osascript = self.root / "fake-osascript"
        fake_shasum = self.root / "fake-shasum"
        payload = desktop / "backup_pr1.py"
        shutil.copyfile(TOOLS / payload.name, payload)
        fake_shasum.write_text(f"#!{sys.executable}\nimport hashlib, sys\n"
                               "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest(), ' -')\n")
        fake_shasum.chmod(0o755)
        script = (TOOLS / launcher.name).read_text()
        launcher.write_text(script.replace("/usr/bin/osascript", str(fake_osascript))
                            .replace("/usr/bin/shasum", str(fake_shasum)))
        digest = "a" * 64
        status = f"Yedek doğrulandı. EFI bölümü ayrıldı.\nSHA-256: {digest}"
        fake_osascript.write_text(f"#!/bin/bash\n/bin/cat <<'RESULT'\n{status}\nRESULT\n")
        fake_osascript.chmod(0o755)
        result = subprocess.run(["bash", launcher], env={**os.environ, "HOME": str(home)},
                                capture_output=True, text=True, check=True)
        target = desktop / "Yedekle-PR1-sonuc.txt"
        self.assertIn(status, result.stdout)
        self.assertRegex(target.read_text(), "^" + re.escape(status) + r"\nTarih \(UTC\): [0-9TZ:-]{20}\n$")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(target.stat().st_uid, os.getuid())

        payload.unlink()
        failure = subprocess.run(["bash", launcher], env={**os.environ, "HOME": str(home)},
                                 capture_output=True, text=True, check=False)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("Yardımcı dosya bulunamadı", target.read_text())
        self.assertNotIn(digest, target.read_text())


if __name__ == "__main__":
    unittest.main()
