"""Exercise the one-shot read-only Recovery inspection without an RX16."""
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
import inspect_pr1 as app

backup, recovery = app.backup, app.recovery
GROUP, RECOVERY = app.TAHOE_GROUP, app.RECOVERY_UUID
LIVE = str(recovery.LIVE_DATA)
SYSTEM_ROWS = ["/dev/disk1s5s1 on / (apfs, sealed, local, read-only, journaled)",
               f"/dev/disk1s7 on {LIVE} (apfs, local, journaled, nobrowse, root data)"]


def put(path, data=b"", mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def version_plist(product, build):
    return plistlib.dumps({"ProductVersion": product, "ProductBuildVersion": build})


class FakeMac(app.Host):
    """Answers the fixed system commands; mounts copy fixture trees into the requested mount points."""

    def __init__(self, root):
        self.calls, self.table, self.images = [], list(SYSTEM_ROWS), {}
        self.recovery_tree, self.image_tree = root / "recovery-volume", root / "image-volume"
        self.recovery_kind, self.stuck, self.elsewhere, self.unmount_lies = "apfs", False, None, False
        self.info = {"/": {"MountPoint": "/", "APFSVolumeGroupID": GROUP, "APFSContainerReference": "disk1"},
                     LIVE: {"MountPoint": LIVE, "VolumeUUID": GROUP, "DeviceIdentifier": "disk1s7",
                            "APFSContainerReference": "disk1"},
                     "disk1s3": {"DeviceIdentifier": "disk1s3", "Internal": True, "FilesystemType": "apfs",
                                 "VolumeUUID": RECOVERY, "APFSContainerReference": "disk1", "MountPoint": ""}}
        self.catalog = [{"ContainerReference": "disk1", "Volumes": [
            {"DeviceIdentifier": "disk1s7", "APFSVolumeUUID": GROUP, "Roles": ["Data"]},
            {"DeviceIdentifier": "disk1s3", "APFSVolumeUUID": RECOVERY, "Roles": ["Recovery"]}]}]

    def verify_clt(self):
        self.calls.append(("verify_clt",))

    def disk_info(self, device):
        return self.info[str(device)]

    def data_volumes(self):
        return self.catalog

    def resolve_data(self, wanted):
        require_live = wanted == GROUP and self.mounted_at("disk1s7", LIVE, "apfs")
        backup.require(require_live, "approved Data volume is not mounted at a verified path")
        return {"uuid": GROUP, "group_uuid": GROUP, "mount": recovery.LIVE_DATA}

    def readonly(self, point):
        return any(f" on {point} (" in row and "read-only" in row for row in self.table)

    def unmounted(self, point):
        self.table = [row for row in self.table if f" on {point} (" not in row]
        for child in Path(point).iterdir():
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()

    def command(self, *args, timeout=30, check=True):
        args = tuple(map(str, args))
        self.calls.append(args)
        out, code = b"", 0
        if args == (backup.MOUNT,):
            out = ("\n".join(self.table) + "\n").encode()
        elif args[:3] == (backup.DISKUTIL, "mount", "readOnly") and args[3] == "-mountPoint":
            point = self.elsewhere or args[4]
            shutil.copytree(self.recovery_tree, point, symlinks=True, dirs_exist_ok=True)
            self.table.append(f"/dev/{args[5]} on {point} ({self.recovery_kind}, local, read-only, nobrowse)")
        elif args[:2] == (backup.DISKUTIL, "unmount"):
            rows = [row for row in self.table if row.split()[0] == args[-1]]
            assert len(rows) == 1, "unmount must name a mounted device"
            self.unmounted(rows[0].split(" on ", 1)[1].rsplit(" (", 1)[0])
            code = int(self.unmount_lies)
        elif args[:2] == (app.HDIUTIL, "attach"):
            assert "-readonly" in args and "-nobrowse" in args
            point, image = args[args.index("-mountpoint") + 1], args[-1]
            shutil.copytree(self.image_tree, point, symlinks=True, dirs_exist_ok=True)
            self.table.append(f"/dev/disk8s1 on {point} (apfs, local, read-only, nobrowse)")
            entities = [{"dev-entry": "/dev/disk7"}, {"dev-entry": "/dev/disk7s1"}, {"dev-entry": "/dev/disk8"},
                        {"dev-entry": "/dev/disk8s1", "mount-point": point, "volume-kind": "apfs"}]
            self.images[image] = (point, entities)
            out = plistlib.dumps({"system-entities": entities})
        elif args[:3] == (app.HDIUTIL, "info", "-plist"):
            out = plistlib.dumps({"images": [{"image-path": path, "system-entities": entities}
                                             for path, (_, entities) in self.images.items()]})
        elif args[:2] == (app.HDIUTIL, "detach"):
            code = 1
            for path, (point, entities) in list(self.images.items()):
                if entities[0]["dev-entry"] == "/dev/" + args[-1] and not self.stuck:
                    self.unmounted(point)
                    del self.images[path]
                    code = 0
        else:
            raise AssertionError(f"unexpected command {args}")
        return subprocess.CompletedProcess(args, code, out, b"")


class InspectTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.work = self.root / "var-root"
        self.work.mkdir()
        self.mac = FakeMac(self.root)
        folder = self.mac.recovery_tree / GROUP
        put(folder / "BaseSystem.dmg", b"image")
        put(folder / "BaseSystem.chunklist")
        put(folder / "SystemVersion.plist", version_plist("26.7.3", "25G342"))
        (self.mac.recovery_tree / "11111111-2222-3333-4444-555555555555").mkdir()
        image = self.mac.image_tree
        put(image / app.VERSION, version_plist("26.7.3", "25G342"))
        for name in ("bin/sh", "bin/zsh", "bin/cp", "usr/bin/ditto", "usr/sbin/diskutil"):
            put(image / name, b"#!", 0o755)
        put(image / "usr/bin/shasum", b"#!", 0o644)
        (image / "usr/bin/python3").symlink_to("/Library/Developer/CommandLineTools/usr/bin/python3")
        (image / "Applications/Utilities/Terminal.app").mkdir(parents=True)
        (image / "Applications/Utilities/Disk Utility.app").mkdir(parents=True)
        put(image / "System/Installation/CDIS/macOS Utilities.app/Contents/Resources/Utilities.plist",
            plistlib.dumps({"Items": [{"Path": "/Applications/Utilities/Terminal.app"},
                                      {"Path": "/Applications/Utilities/Disk Utility.app"}]}))
        tool = "/usr/bin/env"
        for item in (patch.object(app, "WORK_ROOT", self.work), patch.object(app, "HOST_TOOLS", (tool,)),
                     patch.object(app, "ROOT_UID", Path(tool).lstat().st_uid)):
            item.start()
            self.addCleanup(item.stop)

    def run_inspection(self, preflight=False):
        result = app.Inspection(self.mac).run(preflight)
        return result, app.screen(result)

    def assert_released(self):
        self.assertEqual(self.mac.table, SYSTEM_ROWS)
        self.assertEqual(self.mac.images, {})
        self.assertEqual(list(self.work.iterdir()), [])

    def test_preflight_is_clean_and_mounts_nothing(self):
        result, text = self.run_inspection(preflight=True)
        self.assertEqual((result["state"], result["step"]), ("ön koşu temiz", "tamamlandı"), text)
        self.assertIn("Recovery aygıtı: disk1s3", text)
        self.assertIn("Çalışan Data aygıtı: disk1s7", text)
        self.assertEqual({call[0] for call in self.mac.calls}, {"verify_clt", backup.MOUNT})
        self.assertEqual(list(self.work.iterdir()), [])

    def test_preflight_stops_on_every_identity_mismatch(self):
        cases = {
            "running system is not the Tahoe APFS group":
                lambda mac: mac.info["/"].update(APFSVolumeGroupID=RECOVERY),
            "approved Data volume is not mounted":
                lambda mac: mac.table.__setitem__(1, SYSTEM_ROWS[1].replace("(apfs,", "(hfs,")),
            "Recovery UUID was absent or ambiguous":
                lambda mac: mac.catalog[0]["Volumes"].pop(),
            "not in the Tahoe APFS container":
                lambda mac: mac.catalog[0].update(ContainerReference="disk2"),
            "not in the Tahoe APFS container ":
                lambda mac: mac.catalog[0]["Volumes"][1].update(Roles=["Data"]),
            "Recovery volume identity differs":
                lambda mac: mac.info["disk1s3"].update(Internal=False),
            "Recovery volume is already mounted":
                lambda mac: mac.table.append("/dev/disk1s3 on /Volumes/Recovery (apfs, local, nobrowse)"),
            "Recovery volume is already mounted ":
                lambda mac: mac.info["disk1s3"].update(MountPoint="/Volumes/Recovery"),
        }
        for message, change in cases.items():
            with self.subTest(message):
                self.mac = FakeMac(self.root)
                change(self.mac)
                result, text = self.run_inspection(preflight=True)
                self.assertEqual(result["state"], "ön koşu geçmedi")
                self.assertIn(message.strip(), result["error"])
                self.assertFalse(any(call[:2] in ((backup.DISKUTIL, "mount"), (app.HDIUTIL, "attach"))
                                     for call in self.mac.calls))
        with patch.object(app, "HOST_TOOLS", (str(self.root / "missing"),)):
            result, _ = self.run_inspection(preflight=True)
        self.assertEqual(result["error"], "host tool is missing or not a root-owned executable")

    def test_inspection_records_image_version_tools_and_launch_evidence_then_detaches(self):
        result, text = self.run_inspection()
        self.assertEqual((result["state"], result["error"]), ("incelendi", "yok"), text)
        for line in (f"Recovery klasörleri: 11111111-2222-3333-4444-555555555555, {GROUP}",
                     "Tahoe Recovery klasörü: BaseSystem.chunklist, BaseSystem.dmg, SystemVersion.plist",
                     "Klasör SystemVersion: 26.7.3 (25G342)", "Recovery görüntüsü: BaseSystem.dmg",
                     "Görüntü sürümü: 26.7.3 (25G342)", "Araç sh: var", "Araç bash: yok", "Araç kmutil: yok",
                     "Araç shasum: var (çalıştırılamaz)",
                     "Araç python3: bağlantı → /Library/Developer/CommandLineTools/usr/bin/python3",
                     "Uygulamalar Applications/Utilities: Disk Utility.app, Terminal.app",
                     "Menü kanıtı System/Installation/CDIS/macOS Utilities.app/Contents/Resources/Utilities.plist: "
                     "/Applications/Utilities/Disk Utility.app, /Applications/Utilities/Terminal.app",
                     "Terminal'siz başlatma yolu: kanıt yok", "Ayırma: tamam"):
            self.assertIn(line, text.splitlines())
        self.assertIn(app.SELECTOR, text.splitlines())
        mounts = [call for call in self.mac.calls if call[0] in (backup.DISKUTIL, app.HDIUTIL)]
        self.assertEqual([call[:3] for call in mounts],
                         [(backup.DISKUTIL, "mount", "readOnly"), (app.HDIUTIL, "attach", "-readonly"),
                          (app.HDIUTIL, "info", "-plist"), (app.HDIUTIL, "detach", "disk7"),
                          (app.HDIUTIL, "info", "-plist"), (app.HDIUTIL, "info", "-plist"),
                          (backup.DISKUTIL, "unmount", "/dev/disk1s3")])
        self.assert_released()

    def test_a_script_capable_app_is_only_a_candidate(self):
        (self.mac.image_tree / "Applications/Utilities/Script Editor.app").mkdir()
        _, text = self.run_inspection()
        self.assertIn("Terminal'siz başlatma yolu: aday var, Recovery'de çalıştığı doğrulanmadı: "
                      "Applications/Utilities/Script Editor.app", text)

    def test_links_out_of_the_image_are_not_followed(self):
        host_side = self.root / "running-tahoe"
        for name in ("Applications/Script Editor.app", "usr/bin", "Installation/CDIS/x.app/Utilities.plist"):
            (host_side / name).mkdir(parents=True)
        put(host_side / "usr/bin/ditto", b"#!", 0o755)
        image = self.mac.image_tree
        shutil.rmtree(image / "usr")
        shutil.rmtree(image / "System/Installation")
        (image / "Applications").rename(image / "Applications.moved")
        (image / "Applications").symlink_to(host_side / "Applications")
        (image / "usr").symlink_to(host_side / "usr")
        (image / "System/Installation").symlink_to(host_side / "Installation")
        (image / "System/Applications").mkdir()
        (image / "System/Applications/Utilities").symlink_to("../../Applications.moved/Utilities")
        result, text = self.run_inspection()
        self.assertEqual(result["state"], "incelendi", text)
        lines = text.splitlines()
        for line in ("Uygulamalar Applications: bağlantı, izlenmedi",
                     "Uygulamalar Applications/Utilities: bağlantı, izlenmedi",
                     "Uygulamalar System/Applications/Utilities: Disk Utility.app, Terminal.app",
                     "Araç ditto: bağlantı, izlenmedi", "Araç sh: var",
                     "Menü kanıtı System/Installation: bağlantı, izlenmedi",
                     "Terminal'siz başlatma yolu: kanıt yok"):
            self.assertIn(line, lines)
        self.assert_released()

    def test_candidates_are_found_beyond_the_screen_limit(self):
        core = self.mac.image_tree / "System/Library/CoreServices"
        for index in range(app.LIST_LIMIT + 6):
            (core / f"A{index:03}.app").mkdir()
        (core / "Finder.app").mkdir()
        _, text = self.run_inspection()
        self.assertIn("Terminal'siz başlatma yolu: aday var, Recovery'de çalıştığı doğrulanmadı: "
                      "System/Library/CoreServices/Finder.app", text.splitlines())
        apps = next(line for line in text.splitlines() if line.startswith("Uygulamalar System/Library/CoreServices"))
        self.assertTrue(apps.endswith(", …"))

    def test_recovery_is_released_by_its_device_wherever_it_mounted(self):
        self.mac.elsewhere = self.root / "Volumes" / "Recovery"
        self.mac.elsewhere.mkdir(parents=True)
        result, text = self.run_inspection()
        self.assertEqual(result["error"], "Recovery read-only mount could not be verified")
        self.assertIn("Ayırma: tamam", text)
        self.assert_released()
        self.mac = FakeMac(self.root)
        self.mac.unmount_lies = True
        result, text = self.run_inspection()
        self.assertEqual(result["state"], "incelendi", text)
        self.assertEqual([call for call in self.mac.calls if call[:2] == (backup.DISKUTIL, "unmount")],
                         [(backup.DISKUTIL, "unmount", "/dev/disk1s3")])
        self.assert_released()

    def test_missing_tahoe_folder_stops_and_releases(self):
        shutil.rmtree(self.mac.recovery_tree / GROUP)
        result, text = self.run_inspection()
        self.assertEqual((result["state"], result["error"]),
                         ("incelenemedi", "Recovery has no folder for the Tahoe group"))
        self.assertIn("Ayırma: tamam", text)
        self.assert_released()

    def test_missing_image_is_recorded_without_attaching(self):
        (self.mac.recovery_tree / GROUP / "BaseSystem.dmg").unlink()
        result, text = self.run_inspection()
        self.assertEqual((result["state"], result["step"]), ("görüntü bulunamadı", "tamamlandı"))
        self.assertIn("Recovery görüntüsü: bulunamadı", text)
        self.assertIn("Terminal'siz başlatma yolu: incelenemedi", text.splitlines())
        self.assertIn(app.SELECTOR, text.splitlines())
        self.assertFalse(any(call[:2] == (app.HDIUTIL, "attach") for call in self.mac.calls))
        self.assert_released()

    def test_unverified_mounts_and_late_failures_still_release(self):
        self.mac.recovery_kind = "hfs"
        result, _ = self.run_inspection()
        self.assertEqual(result["error"], "Recovery read-only mount could not be verified")
        self.assert_released()
        self.mac = FakeMac(self.root)
        (self.mac.image_tree / app.VERSION).unlink()
        result, text = self.run_inspection()
        self.assertEqual((result["state"], result["step"]), ("incelenemedi", "görüntü içeriği"))
        self.assertIn("Ayırma: tamam", text)
        self.assert_released()

    def test_a_stuck_image_is_reported_and_recovery_is_still_unmounted(self):
        self.mac.stuck = True
        result, text = self.run_inspection()
        self.assertEqual((result["state"], result["error"]), ("incelenemedi", "own mounts could not be detached"))
        self.assertIn("Ayırma: BAŞARISIZ, operatöre bildirin", text)
        self.assertEqual([call[1:] for call in self.mac.calls if call[:2] == (app.HDIUTIL, "detach")],
                         [("detach", "disk7"), ("detach", "-force", "disk7")])
        self.assertTrue(any(call[:2] == (backup.DISKUTIL, "unmount") for call in self.mac.calls))

    def test_sealed_button_runs_preflight_without_approval_and_publishes_the_admin_result(self):
        home = self.root / "home"
        desktop = home / "Desktop"
        desktop.mkdir(parents=True)
        launcher = desktop / "Kurtarma-Incele.command"
        app.seal_button("a" * 40, launcher)
        for item in (str(recovery.CLT_REAL), recovery.CLT_SHA, recovery.CLT_PKG, recovery.CLT_VERSION):
            self.assertIn(item, launcher.read_text())
        for name in ("inspect_pr1.py", "revert_pr1.py", "backup_pr1.py"):
            put(desktop / name, (TOOLS / name).read_bytes())
        fake, marker = self.root / "osascript", self.root / "authorization-called"
        fake_hash = self.root / "shasum"
        put(fake_hash, (f"#!{sys.executable}\nimport hashlib,sys\n"
                        "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest(), ' -')\n").encode(), 0o755)
        text = launcher.read_text().replace("/usr/bin/osascript", str(fake)).replace("/usr/bin/shasum", str(fake_hash))
        start = text.index("readonly CLT_LAUNCH=")
        text = text[:start] + f"readonly CLT_LAUNCH='exec {sys.executable} -I -S -B -X utf8 -c'" + \
            text[text.index("\n", start):]
        launcher.write_text(text)
        env = {**os.environ, "HOME": str(home)}
        report = desktop / "Kurtarma-Incele-sonuc.txt"

        put(fake, f"#!/bin/bash\n/usr/bin/touch '{marker}'\n".encode(), 0o755)
        # Off macOS the bootstrapped payload reaches its first preflight check and stops there.
        completed = subprocess.run(["bash", launcher, "--preflight"], capture_output=True, text=True, env=env)
        self.assertEqual(completed.returncode, 1, completed.stderr)
        self.assertIn("Durum: ön koşu geçmedi", completed.stdout)
        self.assertIn("Hata kategorisi: host tool is missing or not a root-owned executable", completed.stdout)
        self.assertFalse(marker.exists())
        self.assertFalse(report.exists())

        for answer, expected in (("Durum: incelendi\nAyırma: tamam", "Durum: incelendi"),
                                 ("APPROVAL_CANCELED", "Yerel onay iptal edildi.")):
            put(fake, ("#!/bin/bash\n/bin/cat <<'RESULT'\n" + answer + "\nRESULT\n").encode(), 0o755)
            completed = subprocess.run(["bash", launcher], check=True, capture_output=True, text=True, env=env)
            self.assertEqual(report.read_text(), completed.stdout)
            self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
            self.assertIn(expected, report.read_text())
            self.assertIn("Yardımcı commit: " + "a" * 40, report.read_text())
            self.assertFalse(list(desktop.glob(".Kurtarma-Incele-sonuc.*")))

        put(fake, f"#!/bin/bash\n/usr/bin/touch '{marker}'\n".encode(), 0o755)
        for args in ((), ("--preflight",)):
            put(desktop / "inspect_pr1.py", (TOOLS / "inspect_pr1.py").read_bytes() + b"# tampered\n")
            blocked = subprocess.run(["bash", launcher, *args], capture_output=True, text=True, env=env)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn("Yardımcı dosya özeti eşleşmedi.", blocked.stdout)
        self.assertFalse(marker.exists())
        blocked = subprocess.run(["bash", launcher, "--other"], capture_output=True, text=True, env=env)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("Bilinmeyen argüman.", blocked.stdout)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
