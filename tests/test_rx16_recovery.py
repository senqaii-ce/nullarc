"""Exercise the read-only PR1 rollback preflight without an RX16."""
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools/rx16-trial"
sys.path.insert(0, str(TOOLS))
import revert_pr1 as app

BOOT = "11111111-4444-5555-6666-777777777777"
SYSTEM = "22222222-4444-5555-6666-777777777777"
DATA = "33333333-4444-5555-6666-777777777777"
RECOVERY_DATA = "44444444-4444-5555-6666-777777777777"
GROUP = "55555555-4444-5555-6666-777777777777"
RECOVERY_GROUP = "66666666-4444-5555-6666-777777777777"
ESP = "77777777-4444-5555-6666-777777777777"
STORE = "88888888-4444-5555-6666-777777777777"
HIDDEN = "FIXTURE_CONTENT_MUST_NOT_LEAVE_ROOT"


class FakeHost:
    def __init__(self, target, running, efi):
        self.target = target
        self.live = running
        self.efi = efi
        self.boot_id = BOOT
        self.selected = self.volume(target, DATA, GROUP)
        self.environment = self.volume(running, RECOVERY_DATA, RECOVERY_GROUP)

    @staticmethod
    def volume(path, data, group):
        return {"uuid": data, "group_uuid": group, "store_uuid": STORE, "esp_uuid": ESP,
                "esp_device": "disk9s1", "mount": path}

    def resolve_data(self, data_uuid):
        app.require(data_uuid == self.selected["uuid"], "approved Data UUID was absent or ambiguous")
        return dict(self.selected)

    def running(self):
        return {"boot_uuid": self.boot_id, "system_uuid": SYSTEM, "group_uuid": self.environment["group_uuid"],
                "data": dict(self.environment), "kexts": {"org.drip.PhxBringup": "93DC2ED8-4444-5555-6666-777777777777"},
                "gpu_args": "phxdebug=1"}

    def current_boot(self):
        return self.boot_id

    def esp_readonly_mount(self, volume):
        return self.efi

    def binary_uuid(self, path):
        return path.read_text().split()[0]


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.target = self.root / "target"
        self.live = self.root / "running"
        self.efi = self.root / "esp"
        self.host = FakeHost(self.target, self.live, self.efi)
        self.owner = (os.getuid(), os.getgid())
        self.case = app.Recovery(self.host, self.owner)
        self.saved = self.target / app.BACKUP_PATH
        self.saved.mkdir(parents=True, mode=0o700)
        self.saved.parent.chmod(0o700)
        self.put(self.saved.parent / ".backup.lock", b"", 0o600)

        entries = {}
        for key, path in app.TARGETS.items():
            relative = path.lstrip("/")
            target = self.target / relative
            source = self.saved / "rootfs" / relative
            if key == "PhxAccel" or key == "Metal":
                exe, short = app.KEXT_EXEC[path]
                self.put(target / exe, (short + "-4444-5555-6666-777777777777 " + HIDDEN).encode())
            elif key in ("MetalBundleLink", "MetalRuntimeLink"):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to("/value-from-backup")
            elif key == "MetalRuntime":
                self.put(target / "libvulkan.dylib", HIDDEN.encode())
            else:
                self.put(target, HIDDEN.encode())
            source.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                shutil.copytree(target, source)
            else:
                shutil.copy2(target, source, follow_symlinks=False)
            entries[path] = app.backup.tree_inventory(source, include_flags=True)

        self.put(self.live / app.KC, HIDDEN.encode())  # Same bytes, distinct on-disk file.
        self.put(self.efi / app.CONFIG, HIDDEN.encode())
        self.put(self.efi / app.BRINGUP / "Contents/MacOS/PhxBringup",
                 b"93DC2ED8-4444-5555-6666-777777777777 old")
        self.put(self.efi / "EFI/ALT-TAHOE/config.plist", HIDDEN.encode())
        self.put(self.efi / "EFI/ALT-TAHOE/Kexts/PhxBringup.kext/Contents/MacOS/PhxBringup",
                 b"93DC2ED8-4444-5555-6666-777777777777 old")
        (self.saved / "EFI").mkdir()
        shutil.copytree(self.efi / app.EFI, self.saved / app.EFI)
        entries[app.EFI] = app.backup.tree_inventory(self.saved / app.EFI, include_flags=True)
        for marker in app.backup.DAILY_MARKERS[:2] + app.backup.KARAKUTU_MARKERS:
            self.put(self.target / marker.lstrip("/"), b"present")

        raw = json.dumps({"boot_uuid": app.BACKUP_BOOT, "verified": True, "esp_detached": True,
                          "esp_disk_uuid": ESP, "files": entries,
                          "daily_markers": dict(zip(app.backup.DAILY_MARKERS, (True, True, False))),
                          "karakutu": {"markers": dict.fromkeys(app.backup.KARAKUTU_MARKERS, True)}}).encode()
        self.put(self.saved / app.backup.INVENTORY, raw, 0o600)
        pin = patch.object(app, "BACKUP_SHA", app.sha256(raw))
        pin.start()
        self.addCleanup(pin.stop)

    @staticmethod
    def put(path, data, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)

    def proof(self, kc=True, slot="ALT-TAHOE"):
        data = self.host.environment["uuid"]
        result = {"boot_uuid": BOOT, "system_uuid": SYSTEM, "data_uuid": data,
                  "efi": {"volume_uuid": ESP, "config": "EFI/" + slot + "/config.plist",
                          "bringup": "EFI/" + slot + "/Kexts/PhxBringup.kext", "observation_sha256": "a" * 64}}
        if kc:
            result["kc"] = {"volume_uuid": data, "path": app.KC, "observation_sha256": "b" * 64}
        return json.dumps(result).encode()

    def probe(self, evidence=b""):
        return self.case.verify_only(DATA, evidence, app.sha256(evidence) if evidence else "")

    def assert_read_only(self, evidence):
        protected = (self.target, self.efi)
        before = [app.backup.tree_inventory(path) for path in protected]
        result = self.probe(evidence)
        self.assertEqual(before, [app.backup.tree_inventory(path) for path in protected])
        return result

    def test_separate_efi_with_shared_kernel_collection_is_not_independent(self):
        self.host.environment = dict(self.host.selected)
        result = self.assert_read_only(self.proof())
        self.assertEqual(result["state"], "yalnız doğrulandı")
        self.assertEqual(result["classification"], "ortak bileşen var")
        self.assertEqual(result["relationships"], {"data": "ortak", "efi": "ayrı", "kc": "ortak"})

    def test_unresolved_kernel_collection_source_holds_even_with_separate_data_and_efi(self):
        result = self.assert_read_only(self.proof(kc=False))
        self.assertEqual(result["classification"], "kaynak belirsiz")
        self.assertEqual(result["relationships"], {"data": "ayrı", "efi": "ayrı", "kc": "belirsiz"})
        self.assertTrue(result["efi_baseline"])

    def test_independent_recovery_uses_distinct_group_and_boot_sources(self):
        result = self.assert_read_only(self.proof())
        self.assertEqual(result["classification"], "bağımsız")
        self.assertEqual(result["relationships"], {"data": "ayrı", "efi": "ayrı", "kc": "ayrı"})
        text = app.screen(result)
        self.assertIn(f"Çalışan Data UUID: {RECOVERY_DATA}", text)
        self.assertIn(f"Hedef Data UUID: {DATA}", text)
        self.assertIn(f"Çalışan açılış UUID: {BOOT}", text)
        self.assertIn(f"Yedek açılış UUID: {app.BACKUP_BOOT}", text)
        self.assertIn(f"Kurtarma bağımsızlığı: bağımsız", text)
        self.assertNotIn(HIDDEN, text)

    def test_same_group_and_kernel_collection_inode_each_prevent_independence(self):
        self.host.environment["group_uuid"] = GROUP
        self.assertEqual(self.probe(self.proof())["relationships"]["data"], "ortak")
        self.host.environment["group_uuid"] = RECOVERY_GROUP
        (self.live / app.KC).unlink()
        os.link(self.target / app.KC, self.live / app.KC)
        self.assertEqual(self.probe(self.proof())["relationships"]["kc"], "ortak")

    def test_boot_evidence_requires_current_boot_and_sealed_bytes(self):
        evidence = self.proof()
        self.assertIn("digest", self.case.verify_only(DATA, evidence, "a" * 64)["error"])
        self.host.boot_id = "99999999-4444-5555-6666-777777777777"
        self.assertIn("another environment", self.probe(evidence)["error"])
        self.assertEqual(self.probe()["classification"], "kaynak belirsiz")

    def test_final_boot_or_target_drift_discards_a_provisional_independent_result(self):
        selected = dict(self.host.selected)
        changed = dict(selected, group_uuid=RECOVERY_GROUP)
        other_boot = "99999999-4444-5555-6666-777777777777"
        for failure in ("boot", "target"):
            with self.subTest(failure=failure), patch.object(self.host, "current_boot") as current, \
                    patch.object(self.host, "resolve_data") as resolve:
                current.return_value = other_boot if failure == "boot" else BOOT
                resolve.side_effect = [selected, selected, changed if failure == "target" else selected]
                result = self.probe(self.proof())
                self.assertEqual(result["state"], "doğrulanamadı")
                self.assertEqual(result["classification"], "belirsiz")
                self.assertNotIn("relationships", result)
                self.assertNotIn("evidence", result)
                self.assertNotIn("Kurtarma bağımsızlığı: bağımsız", app.screen(result))

    def test_same_esp_requires_observed_distinct_files_for_separation(self):
        proof = self.proof()
        self.assertEqual(self.probe(proof)["relationships"]["efi"], "ayrı")
        self.host.efi = None
        unmounted = self.probe(proof)
        self.assertEqual(unmounted["relationships"]["efi"], "belirsiz")
        self.assertEqual(unmounted["classification"], "kaynak belirsiz")
        self.host.efi = self.efi
        (self.efi / "EFI/ALT-TAHOE/config.plist").unlink()
        self.assertEqual(self.probe(proof)["relationships"]["efi"], "belirsiz")
        self.assertEqual(self.probe(self.proof(slot="OCT-SLEEP"))["relationships"]["efi"], "ortak")

    def test_native_ioreg_queries_chosen_root_and_filters_gpu_arguments(self):
        host = app.Host()
        node = {"IORegistryEntryName": "chosen", "boot-args": b"-v phxdebug=1 phxfb=0 unrelated=" + HIDDEN.encode() + b"\0"}
        with patch.object(host, "command") as run:
            for archive in (node, [node]):
                with self.subTest(shape=type(archive).__name__):
                    run.return_value = subprocess.CompletedProcess([], 0, plistlib.dumps(archive), b"")
                    self.assertEqual(host.gpu_boot_args(), "phxdebug=1 phxfb=0")
                    run.assert_called_with(app.backup.IOREG, "-a", "-r", "-p", "IODeviceTree", "-n", "chosen",
                                           "-d", "1", check=False)
            for raw in (plistlib.dumps([node, node]), b"<?xml version='1.0'?><plist><dict>"):
                run.return_value = subprocess.CompletedProcess([], 0, raw, b"")
                self.assertEqual(host.gpu_boot_args(), "belirlenemedi")

    def test_clt_requires_the_pinned_interpreter_path_digest_and_package(self):
        host = app.Host()
        real = self.root / "python3.9"
        entry = self.root / "python3"
        self.put(real, b"approved binary", 0o755)
        entry.symlink_to(real)
        info = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0, st_gid=0)
        receipt = f"package-id: {app.CLT_PKG}\nversion: {app.CLT_VERSION}\n".encode()
        with patch.object(app, "CLT_REAL", real), patch.object(app, "CLT_ENTRY", entry), \
                patch.object(app, "CLT_SHA", app.sha256(real.read_bytes())), patch.object(app.sys, "executable", str(real)), \
                patch.object(Path, "lstat", return_value=info), patch.object(host, "command") as run:
            run.return_value = subprocess.CompletedProcess([], 0, receipt, b"")
            host.verify_clt()
            run.assert_called_once_with("/usr/sbin/pkgutil", "--pkg-info", app.CLT_PKG)
            run.return_value.stdout = receipt.replace(app.CLT_VERSION.encode(), b"unapproved")
            with self.assertRaisesRegex(app.backup.BackupError, "receipt differs"):
                host.verify_clt()
            real.write_bytes(b"changed")
            with self.assertRaisesRegex(app.backup.BackupError, "digest or mode differs"):
                host.verify_clt()

    def test_wrong_uuid_and_tampered_backup_do_not_open_a_restore_plan(self):
        with self.assertRaisesRegex(app.backup.BackupError, "approved Data UUID"):
            with self.case.validated_target(RECOVERY_DATA, exclusive=True):
                self.fail("wrong disk was selected")
        file = self.saved / "rootfs" / app.KC
        file.write_bytes(b"tampered")
        result = self.probe()
        self.assertEqual(result["state"], "doğrulanamadı")
        self.assertEqual(result["error"], "backup file differs from inventory")
        self.assertEqual((self.target / app.KC).read_bytes(), HIDDEN.encode())

    def test_live_drift_and_unmounted_efi_are_distinct_rehearsal_results(self):
        self.host.efi = None
        result = self.probe()
        self.assertEqual(result["state"], "yalnız doğrulandı")
        self.assertFalse(result["efi_baseline"])
        self.assertIn("salt okunur bağlı değil", app.screen(result))
        (self.target / app.KC).write_bytes(b"unexpected live drift")
        self.assertEqual(self.probe()["error"], "live target differs from backup")

    def test_efi_mount_parser_accepts_25g342_without_mounted_key(self):
        host = app.Host()
        info = {"DiskUUID": ESP, "MountPoint": ""}
        row = f"/dev/disk9s1 on {self.efi} (msdos, local, read-only, nobrowse)\n".encode()
        volume = self.host.selected
        with patch.object(host, "disk_info", return_value=info), patch.object(host, "command") as command, \
                patch.object(host, "ismount", return_value=True), patch.object(host, "readonly", return_value=True):
            command.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertIsNone(host.esp_readonly_mount(volume))
            info["MountPoint"] = str(self.efi)
            command.return_value.stdout = row
            self.assertEqual(host.esp_readonly_mount(volume), self.efi)
            command.return_value.stdout = row.replace(b"read-only, ", b"")
            self.assertIsNone(host.esp_readonly_mount(volume))

    def test_native_target_resolution_uses_uuid_and_verified_sibling_efi(self):
        host = app.Host()
        data = {"DeviceIdentifier": "disk8s9", "APFSVolumeUUID": DATA, "Roles": ["Data"]}
        other = {"DeviceIdentifier": "disk8s7", "APFSVolumeUUID": RECOVERY_DATA, "Roles": ["Data"]}
        container = {"ContainerReference": "disk8", "Volumes": [other, data],
                     "PhysicalStores": [{"DeviceIdentifier": "disk4s2", "DiskUUID": STORE}]}
        info = {"disk8s9": {"DeviceIdentifier": "disk8s9", "VolumeUUID": DATA, "APFSVolumeGroupID": GROUP,
                            "APFSContainerReference": "disk8", "Internal": True, "FilesystemType": "apfs",
                            "MountPoint": str(self.target)},
                "disk4s2": {"DeviceIdentifier": "disk4s2", "ParentWholeDisk": "disk4", "Internal": True,
                            "Content": "Apple_APFS", "DiskUUID": STORE},
                "disk4s1": {"DeviceIdentifier": "disk4s1", "ParentWholeDisk": "disk4", "Internal": True,
                            "Content": "EFI", "DiskUUID": ESP, "DeviceNode": "/dev/disk4s1"}}
        disk_list = {"AllDisksAndPartitions": [{"DeviceIdentifier": "disk4",
                                                "Partitions": [{"Content": "EFI", "DeviceIdentifier": "disk4s1"}]}]}
        with patch.object(host, "data_volumes", return_value=[container]), \
                patch.object(host, "disk_info", side_effect=info.__getitem__), \
                patch.object(host, "disk_plist", return_value=disk_list), \
                patch.object(app, "VOLUMES", self.root), patch.object(host, "command") as command:
            command.return_value = subprocess.CompletedProcess(
                [], 0, f"/dev/disk8s9 on {self.target} (apfs, local, journaled, nobrowse)\n".encode(), b"")
            expected = self.host.volume(self.target, DATA, GROUP)
            self.assertEqual(host.resolve_data(DATA), dict(expected, esp_device="disk4s1"))
            with self.assertRaisesRegex(app.backup.BackupError, "UUID was absent"):
                host.resolve_data(BOOT)
            data["VolumeUUID"] = data.pop("APFSVolumeUUID")
            self.assertEqual(host.resolve_data(DATA), dict(expected, esp_device="disk4s1"))
            info["disk8s9"]["VolumeUUID"] = RECOVERY_DATA
            with self.assertRaisesRegex(app.backup.BackupError, "not mounted at a verified path"):
                host.resolve_data(DATA)

    def test_live_data_mount_comes_from_the_mount_table_not_ismount(self):
        host = app.Host()
        live = str(app.LIVE_DATA)
        data = {"DeviceIdentifier": "disk1s7", "APFSVolumeUUID": DATA, "Roles": ["Data"]}
        container = {"ContainerReference": "disk1", "Volumes": [data],
                     "PhysicalStores": [{"DeviceIdentifier": "disk0s2", "DiskUUID": STORE}]}
        info = {"disk1s7": {"DeviceIdentifier": "disk1s7", "VolumeUUID": DATA, "APFSVolumeGroupID": DATA,
                            "APFSContainerReference": "disk1", "Internal": True, "FilesystemType": "apfs",
                            "MountPoint": live}}
        esp = ("disk0s1", ESP, STORE)
        system = "/dev/disk1s5s1 on / (apfs, sealed, local, read-only, journaled)\n"
        good = f"/dev/disk1s7 on {live} (apfs, local, journaled, nobrowse, root data)\n"
        tables = {
            "mounted": (system + good, True),
            "other device": (system + good.replace("disk1s7", "disk1s8"), False),
            "other path": (system + good.replace(live, "/Volumes/Data"), False),
            "other type": (system + good.replace("(apfs,", "(hfs,"), False),
            "absent": (system, False),
            "stacked": (system + good + f"/dev/disk5s1 on {live} (apfs, local, nobrowse)\n", False),
            "twice": (system + good + good.replace(live, "/Volumes/Data"), False),
        }
        with patch.object(host, "data_volumes", return_value=[container]), \
                patch.object(host, "disk_info", side_effect=info.__getitem__), \
                patch.object(host, "esp_for_store", return_value=esp), \
                patch.object(app.os.path, "ismount", return_value=False), patch.object(host, "command") as command:
            for name, (table, ok) in tables.items():
                with self.subTest(name):
                    command.return_value = subprocess.CompletedProcess([], 0, table.encode(), b"")
                    if ok:
                        self.assertEqual(host.resolve_data(DATA)["mount"], app.LIVE_DATA)
                    else:
                        with self.assertRaisesRegex(app.backup.BackupError, "not mounted at a verified path"):
                            host.resolve_data(DATA)
                    command.assert_called_with(app.backup.MOUNT)

    def test_native_target_resolution_rejects_duplicate_and_conflicting_catalog_uuids(self):
        host = app.Host()
        data = {"DeviceIdentifier": "disk8s9", "APFSVolumeUUID": DATA, "Roles": ["Data"]}
        other = {"DeviceIdentifier": "disk8s7", "VolumeUUID": DATA, "Roles": ["Data"]}
        container = {"Volumes": [data, other]}
        with patch.object(host, "data_volumes", return_value=[container]), patch.object(host, "disk_info") as info:
            with self.assertRaisesRegex(app.backup.BackupError, "UUID was absent or ambiguous"):
                host.resolve_data(DATA)
            container["Volumes"] = [dict(data, VolumeUUID=RECOVERY_DATA)]
            with self.assertRaisesRegex(app.backup.BackupError, "UUID fields disagree"):
                host.resolve_data(DATA)
            info.assert_not_called()

    def test_sealed_desktop_receipt_is_atomic_private_and_cancellation_is_reported(self):
        home = self.root / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)
        launcher = desktop / "Geri-Al-PR1.command"
        evidence_path = desktop / "recovery-boot-evidence.json"
        self.put(evidence_path, self.proof() + b"\n")
        app.seal_button(DATA, "a" * 40, launcher, evidence_path)
        for item in (str(app.CLT_REAL), app.CLT_SHA, app.CLT_PKG, app.CLT_VERSION):
            self.assertIn(item, launcher.read_text())
        for name in ("revert_pr1.py", "backup_pr1.py"):
            self.put(desktop / name, (TOOLS / name).read_bytes())
        fake = self.root / "osascript"
        fake_hash = self.root / "shasum"
        self.put(fake_hash, (f"#!{sys.executable}\nimport hashlib,sys\n"
                             "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest(), ' -')\n").encode(), 0o755)
        text = launcher.read_text().replace("/usr/bin/osascript", str(fake)).replace("/usr/bin/shasum", str(fake_hash))
        launcher.write_text(text)
        report = desktop / "Geri-Al-PR1-sonuc.txt"
        for answer, expected in ((app.screen(self.probe(self.proof())), "Kurtarma bağımsızlığı: bağımsız"),
                                 ("APPROVAL_CANCELED", "Yerel onay iptal edildi.")):
            self.put(fake, ("#!/bin/bash\n/bin/cat <<'RESULT'\n" + answer + "\nRESULT\n").encode(), 0o755)
            completed = subprocess.run(["bash", launcher], check=True, capture_output=True, text=True,
                                       env={**os.environ, "HOME": str(home)})
            self.assertEqual(report.read_text(), completed.stdout)
            self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
            self.assertEqual(report.stat().st_uid, os.getuid())
            self.assertIn(expected, report.read_text())
            self.assertNotIn(HIDDEN, report.read_text())
            self.assertFalse(list(desktop.glob(".Geri-Al-PR1-sonuc.*")))
        self.put(evidence_path, b"tampered")
        marker = self.root / "authorization-called"
        self.put(fake, f"#!/bin/bash\n/usr/bin/touch '{marker}'\n".encode(), 0o755)
        blocked = subprocess.run(["bash", launcher], check=False, capture_output=True, text=True,
                                 env={**os.environ, "HOME": str(home)})
        self.assertNotEqual(blocked.returncode, 0)
        self.assertFalse(marker.exists())
        self.assertIn("Açılış kanıtı özeti eşleşmedi.", report.read_text())


if __name__ == "__main__":
    unittest.main()
