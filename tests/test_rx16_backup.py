"""PR 1 backup with real temporary files and fake macOS disk and boot commands."""
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch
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
                output = plistlib.dumps({
                    "/": {"MountPoint": "/", "APFSContainerReference": "disk3"},
                    app.STORE: {"DeviceIdentifier": app.STORE, "ParentWholeDisk": app.WHOLE,
                                "Content": "Apple_APFS", "APFSContainerReference": "disk3", "DiskUUID": STORE_UUID},
                    app.ESP: {"DeviceIdentifier": app.ESP, "ParentWholeDisk": app.WHOLE, "DeviceNode": "/dev/disk0s1",
                              "Content": "EFI", "Internal": True, "DiskUUID": ESP_UUID,
                              "Mounted": self.mountpoint is not None, "MountPoint": str(self.mountpoint or "")},
                }[terms[-1]])
            elif terms == ["apfs", "list", "-plist", "disk3"]:
                output = plistlib.dumps({"Containers": [{"ContainerReference": "disk3", "PhysicalStores": [
                    {"DeviceIdentifier": self.physical_store, "DiskUUID": STORE_UUID}]}]})
            elif action == "unmount":
                if Path(terms[-1]) != self.mountpoint:
                    raise AssertionError("unmount outside helper's private mountpoint")
                force = "force" in terms
                if force in self.unmount_failures:
                    status = 1
                else:
                    shutil.rmtree(self.mountpoint / "EFI")
                    self.mountpoint = None
            else:
                raise AssertionError("unapproved disk operation")
        elif program == app.FSCK_MSDOS:
            if terms != ["-q", "/dev/disk0s1"]:
                raise AssertionError("only the quick ESP check is allowed")
            status = self.fsck_status
        elif program == app.MOUNT:
            if terms[:-1] != ["-t", "msdos", "-o", "rdonly,nobrowse", "/dev/disk0s1"]:
                raise AssertionError("mount must be read-only, isolated and restricted to the ESP")
            self.mountpoint = Path(terms[-1])
            shutil.copytree(self.root / "esp-fixture", self.mountpoint, dirs_exist_ok=True, symlinks=True)
            status = int(self.mount_error)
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

    def readonly(self, point):
        return self.read_only

    def sync(self):
        pass


class BackupTest(unittest.TestCase):
    def setUp(self):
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
        self.host.mountpoint = self.root / "foreign-mount"
        self.failure(detached=False)
        self.assertFalse(any(call[0] in (app.MOUNT, app.FSCK_MSDOS)
                             or call[:2] == (app.DISKUTIL, "unmount") for call in self.host.commands))

    def test_dirty_esp_aborts_without_mount_or_repair(self):
        self.host.fsck_status = 8
        record = self.failure()
        disk_actions = [call for call in self.host.commands if call[0] in (app.MOUNT, app.FSCK_MSDOS)]
        self.assertEqual(disk_actions, [("/sbin/fsck_msdos", "-q", "/dev/disk0s1")])
        self.assertFalse(any(call[:2] in ((app.DISKUTIL, "mount"), (app.DISKUTIL, "unmount"))
                             or call[0] == "/bin/cp" for call in self.host.commands))
        self.assertEqual(app.screen(record, None),
                         "Yedek alınmadı: EFI bölümü temiz kapatılmamış. Batuhan’a bildirin.")

    def test_clean_esp_mounts_directly_after_quick_check(self):
        record, _ = self.backup.collect(BOOT)
        self.assertTrue(record["verified"])
        check, mount = [call for call in self.host.commands if call[0] in (app.MOUNT, app.FSCK_MSDOS)]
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
        self.assertTrue(any(call[:3] == (app.DISKUTIL, "unmount", "force") for call in self.host.commands))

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

    def test_efi_scope_cannot_be_redirected_through_a_symlink(self):
        shutil.rmtree(self.efi)
        self.efi.symlink_to(self.root / "other")
        self.failure()
        self.assertFalse(any(call[0] == "/bin/cp" for call in self.host.commands))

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


if __name__ == "__main__":
    unittest.main()
