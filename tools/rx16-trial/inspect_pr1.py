"""One-shot read-only inspection of the Tahoe Recovery image for the RX16 PR1 rollback."""
import os
from pathlib import Path
import plistlib
import re
import shlex
import stat
import sys
import tempfile

import backup_pr1 as backup
import revert_pr1 as recovery

RECOVERY_UUID = "A7E7AF35-78C3-44AC-A47B-088242A58442"
TAHOE_GROUP = "9C150647-174B-40AC-94D0-3E224A0656DC"
HDIUTIL = "/usr/bin/hdiutil"
HOST_TOOLS = (backup.DISKUTIL, HDIUTIL, backup.MOUNT, "/usr/bin/osascript", "/usr/bin/shasum", "/usr/sbin/pkgutil")
ROOT_UID = 0
WORK_ROOT = Path(backup.ENV["HOME"])
IMAGE = "BaseSystem.dmg"
VERSION = "System/Library/CoreServices/SystemVersion.plist"
IMAGE_TOOLS = {"sh": "bin/sh", "zsh": "bin/zsh", "bash": "bin/bash", "cp": "bin/cp", "ditto": "usr/bin/ditto",
               "shasum": "usr/bin/shasum", "perl": "usr/bin/perl", "diskutil": "usr/sbin/diskutil",
               "kmutil": "usr/bin/kmutil", "python3": "usr/bin/python3",
               "CLT python3": str(recovery.CLT_REAL).lstrip("/")}
APP_DIRS = ("Applications", "Applications/Utilities", "System/Applications", "System/Applications/Utilities",
            "System/Installation/CDIS", "System/Library/CoreServices")
# Apps that could open a script without Terminal. Presence is not proof that Recovery offers them.
LAUNCHERS = ("Script Editor.app", "Automator.app", "Shortcuts.app", "Finder.app")
MENU_ROOT = "System/Installation"
WALK_LIMIT = 4000
LIST_LIMIT = 64

require = backup.require


UNFOLLOWED = "bağlantı, izlenmedi"
SELECTOR = "OCT'den Recovery'ye seçici yolu: bilinmiyor (düğme okuyamaz)"


def inside(root, relative):
    """The path with every symlink resolved, or None when it leaves root (an absolute or escaping link)."""
    path = (root / relative).resolve()
    return path if path == root or root in path.parents else None


def version(path):
    data = plistlib.loads(recovery.input_file(path, 65536))
    require(isinstance(data, dict), "malformed SystemVersion.plist")
    return f"{data.get('ProductVersion', 'yok')} ({data.get('ProductBuildVersion', 'yok')})"


def names(path, suffix=""):
    entries = sorted(entry.name for entry in os.scandir(path) if entry.name.endswith(suffix))
    return entries[:LIST_LIMIT] + (["…"] if len(entries) > LIST_LIMIT else [])


def tool(root, relative):
    parent = inside(root, Path(relative).parent)
    if parent is None:
        return UNFOLLOWED
    path = parent / Path(relative).name
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "yok"
    if stat.S_ISLNK(info.st_mode):
        return "bağlantı → " + recovery.path_field(os.readlink(path))
    if stat.S_ISDIR(info.st_mode):
        return "klasör"
    return "var" + ("" if info.st_mode & 0o111 else " (çalıştırılamaz)")


def menu_evidence(root):
    """Name the .app strings in any Utilities plist under System/Installation (bounded walk)."""
    found, seen = {}, 0
    top = inside(root, MENU_ROOT)
    if top is None:
        return {MENU_ROOT: [UNFOLLOWED]}
    for directory, subdirs, files in os.walk(top):
        seen += len(subdirs) + len(files)
        require(seen <= WALK_LIMIT, "Recovery menu scan exceeded its limit")
        for name in files:
            if name.endswith(".plist") and "Utilit" in name:
                path = Path(directory, name)
                try:
                    data = plistlib.loads(recovery.input_file(path, 262144))
                except Exception:
                    found[str(path.relative_to(root))] = ["okunamadı"]
                    continue
                apps = set()
                stack = [data]
                while stack:
                    item = stack.pop()
                    if isinstance(item, dict):
                        stack.extend(item.values())
                    elif isinstance(item, list):
                        stack.extend(item)
                    elif isinstance(item, str) and item.endswith(".app") and item.isprintable():
                        apps.add(item[-200:])
                found[str(path.relative_to(root))] = sorted(apps)
    return found


def tool_mode(path):
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


class Host(recovery.Host):
    def mount_rows(self, node=None, point=None):
        return [row for row in os.fsdecode(self.command(backup.MOUNT).stdout).splitlines()
                if (node and row.split(None, 1)[:1] == [node]) or (point and f" on {point} (" in row)]

    def mount_readonly(self, device, point):
        self.command(backup.DISKUTIL, "mount", "readOnly", "-mountPoint", point, device, timeout=120)

    def unmount(self, point, force=False):
        args = ("unmount", "force", point) if force else ("unmount", point)
        return self.command(backup.DISKUTIL, *args, timeout=120, check=False).returncode == 0

    def attach(self, image, point):
        reply = self.command(HDIUTIL, "attach", "-readonly", "-nobrowse", "-noautoopen", "-noverify",
                             "-mountpoint", point, "-plist", image, timeout=600).stdout
        data = plistlib.loads(reply)
        require(isinstance(data, dict) and isinstance(data.get("system-entities"), list), "malformed hdiutil reply")
        return data["system-entities"]

    def attached(self, image):
        """Whole disks of every attachment of this image path, image disk first. Only this run can attach it:
        the path lies inside our private Recovery mount."""
        data = plistlib.loads(self.command(HDIUTIL, "info", "-plist", timeout=120).stdout)
        return [match[1] for item in data.get("images", ()) if item.get("image-path") == str(image)
                for entity in item.get("system-entities", ())
                for match in [re.fullmatch(r"/dev/(disk[0-9]+)", entity.get("dev-entry", ""))] if match]

    def detach(self, device, force=False):
        args = ("detach", "-force", device) if force else ("detach", device)
        return self.command(HDIUTIL, *args, timeout=120, check=False).returncode == 0


class Inspection:
    def __init__(self, host):
        self.host = host

    def preflight(self):
        """Every step that needs no administrator rights. It mounts nothing."""
        host = self.host
        for path in HOST_TOOLS:
            try:
                info = Path(path).lstat()
            except OSError:
                info = None
            require(info and stat.S_ISREG(info.st_mode) and info.st_uid == ROOT_UID and info.st_mode & 0o111,
                    "host tool is missing or not a root-owned executable")
        host.verify_clt()
        root = host.disk_info("/")
        live = host.disk_info(recovery.LIVE_DATA)
        require(root.get("MountPoint") == "/" and recovery.identifier(root["APFSVolumeGroupID"]) == TAHOE_GROUP,
                "running system is not the Tahoe APFS group")
        data = host.resolve_data(live["VolumeUUID"])
        require(data["mount"] == recovery.LIVE_DATA and data["group_uuid"] == TAHOE_GROUP,
                "running Data is not the Tahoe group's mounted Data")
        container_ref = root.get("APFSContainerReference")
        matches = [(container, volume) for container in host.data_volumes() for volume in container["Volumes"]
                   if RECOVERY_UUID in {str(volume.get(key, "")).upper() for key in ("APFSVolumeUUID", "VolumeUUID")}]
        require(len(matches) == 1, "Recovery UUID was absent or ambiguous")
        container, volume = matches[0]
        device = volume["DeviceIdentifier"]
        require(recovery.DEVICE.fullmatch(device) and "Recovery" in volume.get("Roles", ())
                and container["ContainerReference"] == container_ref == live.get("APFSContainerReference"),
                "Recovery volume is not in the Tahoe APFS container")
        info = host.disk_info(device)
        require(info.get("DeviceIdentifier") == device and info.get("Internal") is True
                and info.get("FilesystemType") == "apfs" and recovery.identifier(info["VolumeUUID"]) == RECOVERY_UUID
                and info.get("APFSContainerReference") == container_ref, "Recovery volume identity differs")
        require(not info.get("MountPoint") and not host.mount_rows(node="/dev/" + device),
                "Recovery volume is already mounted")
        return {"container": container_ref, "data_device": live.get("DeviceIdentifier", "belirlenemedi"),
                "recovery_device": device}

    def inspect(self, result):
        host = self.host
        found = result["found"]
        device = found["recovery_device"]
        work = Path(tempfile.mkdtemp(prefix=".nullarc-inspect-", dir=WORK_ROOT)).resolve()
        recovery_point, image_point = work / "recovery", work / "image"
        recovery_point.mkdir(mode=0o700)
        image_point.mkdir(mode=0o700)
        image = recovery_point / TAHOE_GROUP / IMAGE
        try:
            result["step"] = "Recovery bağlama"
            host.mount_readonly(device, recovery_point)
            require(host.mounted_at(device, recovery_point, "apfs") and host.readonly(recovery_point),
                    "Recovery read-only mount could not be verified")
            result["step"] = "Recovery Tahoe klasörü"
            found["recovery_folders"] = names(recovery_point)
            folder = recovery_point / TAHOE_GROUP
            require(folder.is_dir() and not folder.is_symlink(), "Recovery has no folder for the Tahoe group")
            found["folder"] = names(folder)
            folder_version = folder / "SystemVersion.plist"
            if folder_version.is_file() and not folder_version.is_symlink():
                found["folder_version"] = version(folder_version)
            if not (image.is_file() and not image.is_symlink()):
                found["image"] = "bulunamadı"
                return
            result["step"] = "Recovery görüntüsü bağlama"
            entities = host.attach(image, image_point)
            rows = [item for item in entities if item.get("mount-point") == str(image_point)]
            require(len(rows) == 1, "image mount point is ambiguous")
            node = re.fullmatch(r"/dev/(disk[0-9]+(?:s[0-9]+)*)", rows[0].get("dev-entry", ""))
            require(node and host.mounted_at(node[1], image_point, rows[0].get("volume-kind", ""))
                    and host.readonly(image_point), "image read-only mount could not be verified")
            result["step"] = "görüntü içeriği"
            found["image"] = IMAGE
            version_path = inside(image_point, VERSION)
            require(version_path, "image SystemVersion.plist leaves the image")
            found["image_version"] = version(version_path)
            found["tools"] = {label: tool(image_point, path) for label, path in IMAGE_TOOLS.items()}
            found["apps"], found["launchers"] = {}, []
            for directory in APP_DIRS:
                path = inside(image_point, directory)
                if path is None:
                    found["apps"][directory] = UNFOLLOWED
                elif path.is_dir():
                    found["apps"][directory] = names(path, ".app")
                    # Looked up directly: the listing above is cut for the screen.
                    found["launchers"].extend(f"{directory}/{name}" for name in LAUNCHERS
                                              if stat.S_ISDIR(tool_mode(path / name)))
            found["menu"] = menu_evidence(image_point)
        finally:
            try:
                result["detached"] = self.release(device, recovery_point, image, image_point)
            except Exception:
                result["detached"] = False
            for point in (image_point, recovery_point, work):
                try:
                    point.rmdir()
                except OSError:
                    result["detached"] = False

    def release(self, device, recovery_point, image, image_point):
        """Detach only the image this run attached and the Recovery mount it made."""
        host = self.host
        clean = True
        # Detaching the image disk also removes its synthesized APFS container.
        for force in (False, True):
            disks = host.attached(image)
            if disks:
                host.detach(disks[0], force)
        if host.attached(image) or host.mount_rows(point=image_point):
            clean = False
        # By the verified device, wherever diskutil mounted it; the table is read again before force.
        node = "/dev/" + device
        for force in (False, True):
            if host.mount_rows(node=node):
                host.unmount(node, force)
        return clean and not host.mount_rows(node=node, point=recovery_point)

    def run(self, preflight_only):
        result = {"state": "ön koşu geçmedi" if preflight_only else "incelenemedi", "step": "ön koşu",
                  "error": "yok", "found": {}}
        try:
            result["found"] = self.preflight()
            if preflight_only:
                result["state"] = "ön koşu temiz"
                result["step"] = "tamamlandı"
                return result
            self.inspect(result)
            require(result["detached"], "own mounts could not be detached")
            result["state"] = "görüntü bulunamadı" if result["found"].get("image") == "bulunamadı" else "incelendi"
            result["step"] = "tamamlandı"
        except Exception as error:
            result["error"] = str(error) if isinstance(error, backup.BackupError) else type(error).__name__
        return result


def screen(result):
    found = result["found"]
    lines = [f"Durum: {result['state']}", f"Adım: {result['step']}", f"Hata kategorisi: {result['error']}",
             f"Recovery UUID: {RECOVERY_UUID}", f"Tahoe APFS grup UUID: {TAHOE_GROUP}"]
    if "recovery_device" in found:
        lines.extend((f"APFS kapsayıcı: {found['container']}", f"Çalışan Data aygıtı: {found['data_device']}",
                      f"Recovery aygıtı: {found['recovery_device']}"))
    if "recovery_folders" in found:
        lines.append("Recovery klasörleri: " + ", ".join(found["recovery_folders"]))
    if "folder" in found:
        lines.append("Tahoe Recovery klasörü: " + ", ".join(found["folder"]))
        lines.append("Klasör SystemVersion: " + found.get("folder_version", "yok"))
    if "image" in found:
        lines.append("Recovery görüntüsü: " + found["image"])
        if found["image"] == "bulunamadı":
            lines.append("Terminal'siz başlatma yolu: incelenemedi")
    if "image_version" in found:
        lines.append("Görüntü sürümü: " + found["image_version"])
        lines.extend(f"Araç {label}: {state}" for label, state in found["tools"].items())
        lines.extend(f"Uygulamalar {directory}: " + (apps if isinstance(apps, str) else ", ".join(apps) or "yok")
                     for directory, apps in found["apps"].items())
        lines.extend(f"Menü kanıtı {path}: " + (", ".join(apps) or "uygulama adı yok")
                     for path, apps in found["menu"].items())
        if not found["menu"]:
            lines.append("Menü kanıtı: bulunamadı")
        lines.append("Terminal'siz başlatma yolu: " + (
            "aday var, Recovery'de çalıştığı doğrulanmadı: " + ", ".join(found["launchers"])
            if found["launchers"] else "kanıt yok"))
    lines.append(SELECTOR)
    if "detached" in result:
        lines.append("Ayırma: " + ("tamam" if result["detached"] else "BAŞARISIZ, operatöre bildirin"))
    return "\n".join(lines)


def seal_button(helper_sha, destination):
    require(re.fullmatch(r"[a-f0-9]{40}", helper_sha), "reviewed helper commit is invalid")
    root = Path(__file__).resolve().parent
    replacements = {"__HELPER_COMMIT_SHA__": helper_sha,
                    "__PINNED_CLT_LAUNCH__": shlex.quote(recovery.clt_launch()),
                    **{f"__{name.upper()}_SHA256__":
                       recovery.sha256((root / f"{name}_pr1.py").read_bytes().rstrip(b"\n"))
                       for name in ("inspect", "revert", "backup")}}
    text = (root / "Kurtarma-Incele.command").read_text()
    for token, value in replacements.items():
        require(text.count(token) == 1, "inspection template differs")
        text = text.replace(token, value)
    with destination.open("x") as stream:
        stream.write(text)
        os.fchmod(stream.fileno(), 0o755)
    return recovery.sha256(text.encode())


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "seal-button":
        print("Düğme SHA-256", seal_button(sys.argv[2], Path(sys.argv[3])))
        return
    preflight_only = sys.argv[1:] == ["--preflight"]
    # Preflight runs anywhere and reports what it cannot verify; the inspection itself needs macOS and root.
    if not preflight_only and (sys.platform != "darwin" or sys.argv[1:] or os.geteuid() != 0):
        sys.exit(1)
    result = Inspection(Host()).run(preflight_only)
    print(screen(result), flush=True)
    # The administrator run always exits 0 so that osascript returns the result text.
    sys.exit(1 if preflight_only and result["step"] != "tamamlandı" else 0)


if __name__ == "__main__":
    main()
