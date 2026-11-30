"""Owner-approved RX16 installation and recovery for the pinned PR1 trial."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import signal
import stat
import sys
import tempfile

import backup_pr1 as backup
import revert_pr1 as recovery

CANDIDATE = "2e7df0db0a8cbd678f756ab7f86050d14f24a425"
LAUNCHER = "5271e85d394e0ba11fe11d1bfaa789e22c243b59"
BACKUP = Path("/") / recovery.BACKUP_PATH
WORK = backup.ROLLBACK / (".install-PR1-" + recovery.BACKUP_BOOT[:8])
BASE = Path("/Library/NullarcTrial")
STATE = Path("/private/var/db/nullarc-pr1-trial")
PYTHON = recovery.CLT_ENTRY
ACCEL = Path("/Library/Extensions/PhxAccel.kext")
KC = Path("/Library/KernelCollections/AuxiliaryKernelExtensions.kc")
METAL = Path(backup.PLUGIN_HOME) / "NVMTLDriver.bundle"
DRIVER = Path("Contents/MacOS/NVMTLDriver")
ALLOW = Path("/Library/GPUBundles/nvmtl-allow.txt")
DATA = recovery.LIVE_DATA
EFI = Path("EFI/OCT-SLEEP")
BRINGUP = EFI / "Kexts/PhxBringup.kext"
KEXTS = {"org.drip.PhxBringup": (BRINGUP, "PhxBringup", "93DC2ED8"),
         "com.luuumi.PhxAccel": (ACCEL, "PhxAccel", "D2158575")}
ACCEL_ID = "com.luuumi.PhxAccel"
CANDIDATE_IDS = {"org.drip.PhxBringup": "31ACAF85-572E-30FD-AF05-3B0D16B4325C",
                 ACCEL_ID: "0689A3CB-8E8E-3077-A042-B073FAF293DB"}
METAL_ID = "AB7DCA8A-5010-3E93-889B-3B74C9BA1074"
TRIAL_JOBS = ("local.nullarc.pr1-trial", "local.nullarc.pr1-trial.timer")
PLISTS = tuple(Path("/Library/LaunchDaemons") / (job + ".plist") for job in TRIAL_JOBS)
RUNTIME = tuple(Path("/Library/GPUBundles") / path for path in (
    "NVMTLDriver.bundle/Contents/Info.plist", "NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver",
    "nvmtl/libvulkan.dylib", "nvmtl/libvulkan_radeon.dylib", "nvmtl/radeon_icd.json"))
PINNED = {
    "trial.py": "75da8703d9c2e0d449ecacdc9c726cf6845a2dc9b59a8bc9b379732699ed00cd",
    "layout.py": "d7bc53133f435ea33a1064c65854da107b1928411f95a7877049d3c66ee119bb",
    "bringup5.sh": "a1145b7cb47a3b0332c4d005a233400e57e04856f8e3a0c6370c984d76ff8324",
    PLISTS[0].name: "8869eafac51a919f7623b1d1d428a39a269201e0aa1dbe2a0f98114a088eb1d7",
    PLISTS[1].name: "a0ee006e01806859892bfb3a5802773dabc208e2dc1e66d7f32cd28edc365439",
}
BUILD_PINS = {
    "PhxBringup.kext/Contents/Info.plist": "05d17cf6d755730497021298d4f57153066d4d64228fdcf28e358b61a82375a5",
    "PhxBringup.kext/Contents/MacOS/PhxBringup": "1dd5f760bd856041846aa8932714608024f5e8267e1defbc0ba26623c596b292",
    "PhxAccel.kext/Contents/Info.plist": "ec81d6840ce8354be2a007165e31b19956df1349d266ec63be207510e52aea4f",
    "PhxAccel.kext/Contents/MacOS/PhxAccel": "69407e65e32984cf80d31b8376b30289e9dbcf38c402957e8940357857389dc6",
    "PhxAccel.kext/Contents/_CodeSignature/CodeResources": "6686de10a28a2fe11b36cbb86dcbacc827cfc4ea116b4dabf1845e5aee629e9b",
    "NVMTLDriver": "9ae0cde623436e66bbc2b3dc4be2d250a37d00ee4de77ffc2cce4ea3f5343e1d",
    "phxctl/phxctl": "58915335be6c5d946203a7d3e343cb916f6bb9ef303579ab3edfc2413fd0e28e",
    "phxctl/mesboot": "af1b12e66be141a9aeca37e934c15c8013b79984a27130b054f10c6aeb186cb4",
    "fw/gc_11_0_1_imu.bin": "ac71f4eec713fc35b4a1fe27531e3eb04edd81eeac2cef64df01ac50d8510805",
    "fw/gc_11_0_1_me.bin": "62c5e749ad848941e5d8b85f66eeb2b969ee82919724dfd94dbf6e354be8befc",
    "fw/gc_11_0_1_mec.bin": "b0a4006b3934adc1d7996e6d901206dea37203b4839debe4a5ed4e393a615cbb",
    "fw/gc_11_0_1_mes1.bin": "3a8b60ea88b7adbbc71da0ddee0370d5d65c1d66186fd4f4ba9d16a854b24db8",
    "fw/gc_11_0_1_mes_2.bin": "962f56c7e661479e3cabf89c1fcd6344f10cfa8b8d1f672fc445bb21414c1392",
    "fw/gc_11_0_1_pfp.bin": "449c72cae1c57838185197ad4003aeee7ccbdba892a28bb2624d9e85f57a2df1",
    "fw/gc_11_0_1_rlc.bin": "5f07dc1f0a75ecd9cb56d805ea869184a50ed9e43d811ebf833b8906534650ef",
    "fw/psp_13_0_4_toc.bin": "11e3529d748e2b6b204681183360a6ead80665b8deda996dfcf35973f789fc3d",
    "fw/sdma_6_0_1.bin": "708c2c2c45262c98ebe8e34e32c3f1ce8eb5b007bab560c9ea9b576a8e4d6768",
}
METAL_DEPS = (
    "/System/Library/Frameworks/CoreFoundation.framework/Versions/A/CoreFoundation",
    "/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation",
    "/System/Library/Frameworks/IOKit.framework/Versions/A/IOKit",
    "/System/Library/Frameworks/IOSurface.framework/Versions/A/IOSurface",
    "/System/Library/Frameworks/Metal.framework/Versions/A/Metal",
    "/usr/lib/libSystem.B.dylib",
    "/usr/lib/libobjc.A.dylib",
)
FW = tuple("fw/" + name + ".bin" for name in (
    "psp_13_0_4_toc", "gc_11_0_1_pfp", "gc_11_0_1_me", "gc_11_0_1_mec", "sdma_6_0_1",
    "gc_11_0_1_mes_2", "gc_11_0_1_mes1", "gc_11_0_1_imu", "gc_11_0_1_rlc"))
TOOLS = ("phxctl/phxctl", "phxctl/mesboot")
PACKAGE = tuple(name for name in PINNED if not name.endswith(".plist")) + TOOLS + FW
ASSETS = {*PINNED, *BUILD_PINS}
ACTIONS = ("install", "verify-arm", "cancel-arm", "revert", "restore")
UNCERTAIN_ARM = ("arming", "arm-uncertain", "arm-canceling")
LIMIT = 7680
SHA256 = re.compile(r"[a-f0-9]{64}")
SHA1 = re.compile(r"[a-f0-9]{40}")
IDENT = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
EMPTY = "yok"
# Restore supported user/system flags from the backup. Leave filesystem-managed bits alone.
RESTORABLE_FLAGS = 0x001F800F

require = backup.require
failure = backup.record_failure


def digest(data):
    return hashlib.sha256(data).hexdigest()


def plain(path):
    return not path.is_symlink() and path.is_file()


def open_nofollow(path):
    """Open each component without following links, including user staging parents."""
    require(path.is_absolute() and ".." not in path.parts, "invalid input path")
    parent = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in path.parts[1:-1]:
            next_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = next_fd
        return os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)


def read_file(path, limit=None):
    with os.fdopen(open_nofollow(path), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode), "expected a regular input file")
        if limit is None:
            return stream.read()
        require(info.st_size <= limit, "input exceeds its size limit")
        data = stream.read(limit + 1)
        require(len(data) <= limit, "input exceeds its size limit")
        return data


def atomic(path, value, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(value)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            backup.sync_file(stream.fileno())
            os.replace(pending, path)
            backup.sync_dir(path.parent)
        finally:
            pending.unlink(missing_ok=True)


def write_json(path, data):
    atomic(path, (json.dumps(data, sort_keys=True) + "\n").encode())


def remove(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def present(path):
    return os.path.lexists(path)


def core(entries):
    return {relative: {key: value for key, value in record.items() if key not in ("st_flags", "st_flag_names")}
            for relative, record in entries.items()}


def matches(path, entries):
    return present(path) and backup.tree_inventory(path) == core(entries)


def receipt(path, expected):
    raw = read_file(path, 65536)
    require(SHA256.fullmatch(expected) and digest(raw) == expected, "candidate receipt digest mismatch")
    data = json.loads(raw)
    require(set(data) == {"candidate_sha", "launcher_sha", "files", "metal_dependencies", "python_sha256"}
            and data["candidate_sha"] == CANDIDATE and data["launcher_sha"] == LAUNCHER,
            "wrong candidate or launcher")
    require(data["python_sha256"] == recovery.CLT_SHA, "Python receipt differs from approved digest")
    files = data["files"]
    require(ASSETS == files.keys(), "candidate asset list differs from approved build")
    for name, item in files.items():
        require(set(item) == {"sha256", "size"} and type(item["size"]) is int
                and 0 < item["size"] <= 64 * 1024 * 1024, "invalid candidate asset")
        pin = PINNED.get(name, BUILD_PINS.get(name))
        require(pin == item["sha256"], "approved build file changed")
    deps = data["metal_dependencies"]
    require(isinstance(deps, list) and tuple(sorted(deps)) == METAL_DEPS, "unapproved Metal dependencies")
    return data


def stage_assets(source, destination, files):
    for name, expected in sorted(files.items()):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(open_nofollow(source / name), "rb") as reader, target.open("xb") as writer:
            info = os.fstat(reader.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size == expected["size"], "candidate asset size mismatch")
            sha = hashlib.sha256()
            remaining = expected["size"]
            while remaining:
                block = reader.read(min(remaining, 1024 * 1024))
                require(block, "candidate asset ended early")
                writer.write(block)
                sha.update(block)
                remaining -= len(block)
            require(not reader.read(1) and sha.hexdigest() == expected["sha256"], "candidate asset digest mismatch")
            executable = name in (*TOOLS, "bringup5.sh", "NVMTLDriver") or "/Contents/MacOS/" in name
            os.fchmod(writer.fileno(), 0o755 if executable else 0o644)
        for parent in target.parents:
            if parent == destination:
                break
            parent.chmod(0o755)


class Host(recovery.Host):
    def ac(self):
        output = self.command("/usr/bin/pmset", "-g", "batt").stdout.splitlines()
        require(output and output[0] == b"Now drawing from 'AC Power'", "AC power is not confirmed")

    def no_arm(self):
        result = self.command(backup.NV, "phxfb-boot", check=False)
        return (result.returncode != 0 and b"phxfb-boot" in result.stderr
                and b"data was not found" in result.stderr)

    def require_gpu_off(self, expected):
        require(self.current_boot() == expected, "boot UUID changed")
        for name, present in (("PhxAMDFB", False), ("NMXAccel", False), ("IONDRVFramebuffer", True)):
            result = self.command(backup.IOREG, "-r", "-c", name, "-d", "1")
            require(bool(result.stdout.strip()) == present, "GPU-off state was not confirmed")

    def cancel_arm(self):
        self.command(backup.NV, "-d", "phxfb-boot", check=False)
        self.command(backup.NV, "IONVRAM-FORCESYNCNOW-PROPERTY=phxfb")
        require(self.no_arm(), "NVRAM arming absence was not confirmed")

    def protections(self):
        output = self.command("/usr/bin/csrutil", "status").stdout.strip()
        require(output == b"System Integrity Protection status: disabled.",
                "current system protection does not allow this installation")

    def esp_info(self, device, identity):
        match = re.fullmatch(r"(disk[0-9]+)s[0-9]+", device)
        require(match, "invalid EFI partition identifier")
        info = self.disk_info(device)
        require(info.get("DeviceIdentifier") == device and info.get("ParentWholeDisk") == match[1]
                and info.get("DeviceNode") == "/dev/" + device and info.get("Content") == "EFI"
                and info.get("Internal") is True and backup.validate_boot(info["DiskUUID"]) == identity,
                "EFI partition identity mismatch")
        return info

    def esp_state(self, device, identity, point):
        node = "/dev/" + device
        for attempt in range(backup.MOUNT_REFRESH_RETRIES + 1):
            reported = self.esp_info(device, identity).get("MountPoint", "")
            require(isinstance(reported, str), "invalid EFI MountPoint in Disk Utility")
            rows = [row for row in os.fsdecode(self.command(backup.MOUNT).stdout).splitlines()
                    if row.split(None, 1)[:1] == [node]]
            require(len(rows) <= 1, "ambiguous EFI mount table")
            if rows:
                break
            if not reported:
                require(not self.ismount(point), "private EFI mountpoint is still mounted")
                return None
            require(attempt < backup.MOUNT_REFRESH_RETRIES, "EFI MountPoint disagrees with the mount table")
            backup.sleep(1)
        match = re.fullmatch(re.escape(node) + r" on (/.+) \(([^()]*)\)", rows[0])
        require(match and (not reported or reported == match[1]), "EFI MountPoint disagrees with the mount table")
        return match[1], "read-only" in {flag.strip() for flag in match[2].split(",")}

    def mount_internal(self, device, identity, point, readonly):
        node = "/dev/" + device
        self.command(backup.FSCK_MSDOS, "-q", node, timeout=75)
        require(self.esp_state(device, identity, point) is None, "EFI partition appeared while checking")
        flags = "rdonly,nobrowse" if readonly else "nobrowse"
        self.command(backup.MOUNT, "-t", "msdos", "-o", flags, node, point, timeout=90)

    def detach_internal(self, device, identity, point):
        entry = self.esp_state(device, identity, point)
        if entry is None:
            return
        require(entry[0] == str(point), "EFI partition is mounted elsewhere")
        self.command(backup.UMOUNT, point, timeout=75)
        require(self.esp_state(device, identity, point) is None, "EFI detach could not be verified")

    def job(self, name):
        domain = "system/" + name
        result = self.command(backup.LAUNCHCTL, "print", domain, check=False)
        require(result.returncode == 0 or (result.returncode == 113 and b"Could not find service" in result.stderr),
                "launchd load state could not be read")
        text = self.command(backup.LAUNCHCTL, "print-disabled", "system").stdout
        quoted = ('"' + name + '"').encode()
        match = re.search(re.escape(quoted) + rb"\s*=>\s*(disabled|enabled|true|false)\b", text)
        require(b"disabled services" in text and (match or quoted not in text),
                "launchd disabled state could not be read")
        return {"loaded": result.returncode == 0, "disabled": bool(match and match[1] in (b"disabled", b"true"))}

    def recorder_isolated(self, watchdog):
        state = self.job(backup.KARAKUTU)
        require(state["disabled"] and not state["loaded"], "recorder is not isolated")
        running = self.command("/usr/bin/pgrep", "-f", r"[/]usr/local/libexec/rx16_karakutu[.]py", check=False)
        require(running.returncode == 1, "recorder process is still active or cannot be checked")
        if watchdog:
            require(self.command(backup.SYSCTL, "-n", "debug.phx_wdt_state").stdout.strip() == b"0",
                    "old watchdog did not disarm")

    def stop_recorder(self):
        self.command(backup.LAUNCHCTL, "disable", "system/" + backup.KARAKUTU)
        if self.job(backup.KARAKUTU)["loaded"]:
            self.command(backup.LAUNCHCTL, "bootout", "system/" + backup.KARAKUTU)

    def restore_job(self, name, saved):
        current = self.job(name)
        domain = "system/" + name
        if current["loaded"] and not saved["loaded"]:
            self.command(backup.LAUNCHCTL, "bootout", domain)
        elif saved["loaded"] and not current["loaded"]:
            self.command(backup.LAUNCHCTL, "enable", domain)
            self.command(backup.LAUNCHCTL, "bootstrap", "system", "/Library/LaunchDaemons/" + name + ".plist")
        if self.job(name)["disabled"] != saved["disabled"]:
            self.command(backup.LAUNCHCTL, "disable" if saved["disabled"] else "enable", domain)
        require(self.job(name) == saved, "launchd rollback state differs")

    def loaded_kexts(self, expected):
        lines = self.command("/usr/bin/kmutil", "showloaded").stdout.decode().splitlines()
        for name, ident in expected.items():
            matching = [line for line in lines if re.search(r"\s" + re.escape(name) + r"\s", line)]
            require(len(matching) == 1 and ident in matching[0].upper(), "loaded kext UUID mismatch")

    def kc_contents(self, path):
        output = self.command("/usr/bin/kmutil", "inspect", "-a", "x86_64", "-A", path,
                              "--show-kext-uuids", timeout=120).stdout.decode()
        result = {}
        for row in output.splitlines():
            fields = row.split()
            if fields and re.fullmatch(r"[\w-]+(?:\.[\w-]+){2,}", fields[0]):
                ids = IDENT.findall(row)
                require(fields[0] not in result and len(ids) == 1, "ambiguous kernel collection entries")
                result[fields[0]] = ids[0].upper()
        require(ACCEL_ID in result, "PhxAccel is missing from kernel collection")
        return result

    def make_kc(self, path):
        repositories = ("/Library/Extensions", "/Library/Apple/System/Library/Extensions")
        extra = []
        hda = Path("/Library/Extensions/AppleHDA.kext")
        if hda.is_dir():
            extra = [hda, *(hda / "Contents/PlugIns" / (name + ".kext") for name in
                            ("IOHDAFamily", "AppleHDAController", "DspFuncLib", "AppleHDAHardwareConfigDriver",
                             "AppleMikeyDriver"))]
        bundles = [flag for bundle in (ACCEL, *extra) for flag in ("--bundle-path", bundle)]
        self.command("/usr/bin/kmutil", "create", "-n", "aux", "--volume-root", "/",
                     "--allow-missing-kdk", "--kernel", "/System/Library/Kernels/kernel",
                     "-B", "/System/Library/KernelCollections/BootKernelExtensions.kc",
                     "-S", "/System/Library/KernelCollections/SystemKernelExtensions.kc",
                     "--repository", repositories[0], "--repository", repositories[1],
                     *bundles, "-A", path, "-z", timeout=1200)

    def lint(self, path):
        self.command("/usr/bin/plutil", "-lint", path)

    def verify_signature(self, path):
        self.command("/usr/bin/codesign", "--verify", "--strict", "--deep", path)

    def sign(self, path):
        self.command("/usr/bin/codesign", "--force", "--sign", "-", path, timeout=120)

    def dependencies(self, path):
        lines = self.command("/usr/bin/otool", "-arch", "x86_64", "-L", path).stdout.decode().splitlines()
        require(len(lines) > 1 and lines[0].endswith(":"), "Metal dependencies could not be read")
        result = []
        for row in lines[1:]:
            match = re.fullmatch(r"\s+(\S+) \(compatibility version [^,]+, current version [^)]+\)", row)
            require(match, "invalid Metal load command")
            result.append(match[1])
        return sorted(result)

    def copy(self, source, destination, flags=True):
        if flags:
            self.command("/bin/cp", "-RpPx", source, destination, timeout=600)
        else:
            super().copy(source, destination)

    def copy_fat(self, source, destination):
        self.command("/bin/cp", "-RPxX", source, destination, timeout=600)

    def restore_flags(self, path, entries):
        for relative, entry in reversed(tuple(entries.items())):
            target = path / relative
            info = target.lstat()
            recorded = entry.get("st_flags", 0) & RESTORABLE_FLAGS
            if (getattr(info, "st_flags", 0) & RESTORABLE_FLAGS) != recorded:
                os.chflags(target, (info.st_flags & ~RESTORABLE_FLAGS) | recorded, follow_symlinks=False)
                require(target.lstat().st_flags & RESTORABLE_FLAGS == recorded, "restored source flags differ")

    def run_trial(self, action, *args):
        self.command(PYTHON, "-I", "-S", "-c",
                     "import sys,runpy; sys.path.insert(0,'/Library/NullarcTrial');"
                     "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')",
                     BASE / "trial.py", action, *args, timeout=120)


class Installer:
    def __init__(self, host, root=Path("/"), owner=(0, 0)):
        self.host = host
        self.root = root
        self.owner = owner
        self.work = self.at(WORK)
        self.saved = self.at(BACKUP)
        self.point = self.work / "esp"
        self.journal = self.work / "journal.json"
        self.report = {"state": "başarısız", "inventory": EMPTY, "manifest": EMPTY,
                       "rollback": EMPTY, "esp": EMPTY}
        self.data = {}
        self.old = {}
        self.disk = None
        self.boot = None
        self.disk_identity = None

    def at(self, path):
        return self.root / str(path).lstrip("/")

    @contextmanager
    def step(self, name):
        try:
            yield
        except Exception as error:
            failure(self.report, name, error)
            raise

    def private(self, path):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid) == self.owner
                and stat.S_IMODE(info.st_mode) == 0o700, "private directory identity differs")

    def trusted_parent(self, path):
        for directory in path.parents:
            if directory == self.root.parent:
                break
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner[0] and not info.st_mode & 0o022,
                    "unsafe installation parent")

    @contextmanager
    def lock(self, check_backup_path=True):
        self.trusted_parent(self.saved)
        self.private(self.saved.parent)
        if check_backup_path:
            self.private(self.saved)
        # This lock already exists from the approved backup. Open it read-only.
        with os.fdopen(open_nofollow(self.saved.parent / ".backup.lock"), "rb") as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid) == self.owner
                    and stat.S_IMODE(info.st_mode) == 0o600, "unsafe backup lock")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def online_identity(self, volume):
        mount = DATA if self.root == Path("/") else self.root
        origin = self.host.disk_info("/")
        require(volume["mount"] == mount and origin.get("MountPoint") == "/"
                and origin.get("Internal") is True
                and recovery.identifier(origin["APFSVolumeGroupID"]) == volume["group_uuid"],
                "selected Data UUID does not belong to the running system")
        return {key: volume[key] for key in ("uuid", "group_uuid", "store_uuid", "esp_uuid")}

    def bind_target(self, plan):
        volume = plan["volume"]
        self.disk_identity = self.online_identity(volume)
        self.old = plan["inventory"]
        self.saved = plan["saved"]
        self.disk = (volume["esp_device"], volume["esp_uuid"])
        self.report["inventory"] = recovery.BACKUP_SHA

    def archive_untouched_preparation(self):
        if not present(self.work):
            return
        self.private(self.work)
        if present(self.journal):
            previous = json.loads(read_file(self.journal))
            require(previous["candidate"] == CANDIDATE and previous["inventory"] == recovery.BACKUP_SHA
                    and previous["disk"] == self.disk_identity and not previous["touched"]
                    and previous["phase"] in ("preparing", "rolled-back", "restored"),
                    "existing journal records an installation or unresolved change")
        else:
            require(all(child == self.point and child.is_dir() and not child.is_symlink()
                        and not any(child.iterdir()) for child in self.work.iterdir()),
                    "existing work directory has no verifiable journal")
        require(self.host.esp_state(*self.disk, self.point) is None,
                "EFI must be detached before retrying preparation")
        archive = Path(tempfile.mkdtemp(prefix=self.work.name + ".aborted-", dir=self.work.parent))
        os.rename(self.work, archive / "attempt")
        backup.sync_dir(archive)
        backup.sync_dir(self.work.parent)

    def old_entry(self, name):
        if name == BRINGUP:
            base = str(name.relative_to(EFI))
            return {str(Path(relative).relative_to(base)): entry
                    for relative, entry in self.old["files"][str(EFI)].items()
                    if relative == base or relative.startswith(base + "/")}
        return self.old["files"][str(name)]

    def fixed_live(self):
        names = (ACCEL, KC, METAL, Path(backup.PLUGIN_HOME) / "nvmtl", ALLOW,
                 *map(Path, backup.LINKS + backup.PLISTS + backup.SCRIPTS))
        for name in names:
            require(matches(self.at(name), self.old_entry(name)), "installed baseline differs from backup")
        for link, target in zip(backup.LINKS, (METAL, Path(backup.PLUGIN_HOME) / "nvmtl")):
            require(self.at(link).resolve(strict=True) == self.at(target), "Metal link target differs")
        self.check_markers()
        for path in (ACCEL, KC, METAL, BASE, STATE, *PLISTS):
            self.trusted_parent(self.at(path))
            require(not self.host.readonly(self.at(path).parent), "installation target is on a read-only volume")
            require(not any(present(side) for side in self.sides(self.at(path))), "stale installation staging path")

    def check_markers(self):
        for paths, values in ((backup.DAILY_MARKERS, self.old["daily_markers"]),
                              (backup.KARAKUTU_MARKERS, self.old["karakutu"]["markers"])):
            for name in paths:
                path = self.at(name)
                require((present(path) == values[name]) and (not values[name] or plain(path)),
                        "daily or recorder marker differs")
        require(all(self.old["daily_markers"][name] for name in backup.DAILY_MARKERS[:2]),
                "daily off or block marker is absent")

    @contextmanager
    def esp(self, readonly, allow_existing=False):
        device, identity = self.disk
        self.report["esp"] = "ayrıldığı doğrulanmadı"
        with self.step("mount"):
            entry = self.host.esp_state(device, identity, self.point)
            require(entry is None or (allow_existing and entry == (str(self.point), readonly)),
                    "EFI partition already mounted")
        try:
            with self.step("mount"):
                if entry is None:
                    self.host.mount_internal(device, identity, self.point, readonly)
                require(self.host.esp_state(device, identity, self.point) == (str(self.point), readonly)
                        and self.host.ismount(self.point) and self.host.readonly(self.point) == readonly,
                        "EFI mount options could not be verified")
            yield
        finally:
            try:
                self.host.detach_internal(device, identity, self.point)
                self.report["esp"] = "ayrıldı"
            except Exception as error:
                failure(self.report, "detach", error)
                raise

    def save(self, phase=None):
        if phase is not None:
            self.data["phase"] = phase
        write_json(self.journal, self.data)

    def load(self):
        self.private(self.work)
        self.data = json.loads(read_file(self.journal))
        require(self.data["candidate"] == CANDIDATE and self.data["inventory"] == recovery.BACKUP_SHA,
                "installation journal does not match this package")
        if self.data.get("manifest"):
            self.report["manifest"] = self.data["manifest"]

    def old_binary_uuids(self):
        result = {}
        for label, (name, executable, initial) in KEXTS.items():
            source = self.saved / name if not name.is_absolute() else self.saved / "rootfs" / str(name).lstrip("/")
            ident = self.host.binary_uuid(source / "Contents/MacOS" / executable)
            require(ident.startswith(initial), "rollback bundle UUID differs")
            result[label] = ident
        require(self.host.binary_uuid(self.saved / "rootfs" / str(METAL / DRIVER).lstrip("/")).startswith("2CA863F6"),
                "rollback Metal UUID differs")
        return result

    def validate_kext(self, path, label, exe, signature=True):
        config = path / "Contents/Info.plist"
        self.host.lint(config)
        info = plistlib.loads(read_file(config))
        require(info.get("CFBundleIdentifier") == label and info.get("CFBundleExecutable") == exe,
                "kext identity differs")
        if signature:
            self.host.verify_signature(path)
        return self.host.binary_uuid(path / "Contents/MacOS" / exe)

    def build_private(self, candidate, approved):
        stage = self.work / "candidate"
        stage.mkdir(mode=0o700)
        stage_assets(candidate, stage, approved["files"])
        ids = {label: self.validate_kext(stage / name.name, label, exe, signature=name == ACCEL)
               for label, (name, exe, _) in KEXTS.items()}
        require(ids == CANDIDATE_IDS, "staged kext UUID differs from the approved build")
        for path in PLISTS:
            self.host.lint(stage / path.name)
        self.host.verify_clt()
        require(self.host.dependencies(stage / "NVMTLDriver") == sorted(approved["metal_dependencies"]),
                "staged Metal dependencies differ")
        metal = self.work / METAL.name
        self.host.copy(self.at(METAL), metal, False)
        binary = metal / DRIVER
        require(plain(binary), "staged Metal executable is not regular")
        atomic(binary, read_file(stage / "NVMTLDriver"), 0o755)
        self.host.sign(metal)
        self.host.verify_signature(metal)
        ident = self.host.binary_uuid(binary)
        require(ident == METAL_ID and self.host.dependencies(binary) == sorted(approved["metal_dependencies"]),
                "signed Metal identity or dependencies differ")
        self.verify_metal_delta(metal)
        return stage, ids, ident, backup.hash_file(binary)

    def verify_metal_delta(self, metal):
        def without_signature(entries):
            return {name: item for name, item in core(entries).items()
                    if name != str(DRIVER) and not name.startswith("Contents/_CodeSignature/") and
                    name != "Contents/_CodeSignature"}
        require(without_signature(backup.tree_inventory(metal)) == without_signature(self.old_entry(METAL)),
                "Metal bundle changed outside its executable and signature")

    @staticmethod
    def sides(path):
        return (path.with_name("." + path.name + ".nullarc-pr1-new"),
                path.with_name("." + path.name + ".nullarc-pr1-old"))

    def record_target(self, key):
        require(key not in self.data["touched"], "installation target already recorded")
        self.data["touched"].append(key)
        self.save()

    def replace(self, key, path, source, baseline=None, fat=False):
        fresh, retired = self.sides(path)
        require(not present(fresh) and not present(retired), "installation staging path already exists")
        if baseline is None:
            require(not present(path), "unexpected pre-existing installation target")
        else:
            require(matches(path, baseline), "old target changed before installation")
        self.record_target(key)
        if fat:
            self.host.copy_fat(source, fresh)
            source_inventory = backup.tree_inventory(source)
            observed = backup.tree_inventory(fresh)
            require(self.content_only(observed) == self.content_only(source_inventory), "EFI staging differs")
            self.host.lint(fresh / "Contents/Info.plist")
        else:
            self.host.copy(source, fresh)
            require(matches(fresh, backup.tree_inventory(source)), "installation staging differs")
        self.host.sync()
        if baseline is not None:
            os.rename(path, retired)
        os.rename(fresh, path)
        self.host.sync()
        require(not present(fresh) and present(path), "target publish could not be verified")

    @staticmethod
    def content_only(entries):
        return {name: {key: value for key, value in item.items() if key in ("kind", "sha256", "target")}
                for name, item in entries.items()}

    def install_package(self, stage, ids, old_ids, metal_id, metal_sha, approved):
        package = self.work / "launcher"
        package.mkdir(mode=0o755)
        package.chmod(0o755)
        for name in PACKAGE:
            target = package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.parent.chmod(0o755)
            self.host.copy(stage / name, target)
        state = self.work / "new-state"
        state.mkdir(mode=0o700)
        self.replace("package", self.at(BASE), package)
        for index, path in enumerate(PLISTS):
            self.replace("plist" + str(index), self.at(path), stage / path.name)
        self.replace("state", self.at(STATE), state)
        binary = self.at(METAL / DRIVER)
        self.host.verify_signature(self.at(METAL))
        require(self.host.binary_uuid(binary) == metal_id and backup.hash_file(binary) == metal_sha
                and self.host.dependencies(binary) == sorted(approved["metal_dependencies"]),
                "published Metal signature or binary differs")
        self.verify_metal_delta(self.at(METAL))
        files = {}
        runtime_targets = (METAL / "Contents/Info.plist", METAL / DRIVER,
                           *(Path(backup.PLUGIN_HOME) / "nvmtl" / item.name for item in RUNTIME[2:]))
        for name, expected in zip(RUNTIME, runtime_targets):
            require(self.at(name).resolve(strict=True) == self.at(expected).resolve(strict=True),
                    "published Metal runtime target differs")
        runtime_roots = (METAL, Path(backup.PLUGIN_HOME) / "nvmtl")
        runtime_files = []
        for directory in runtime_roots:
            for relative, entry in backup.tree_inventory(self.at(directory)).items():
                if entry["kind"] != "directory":
                    path = directory / relative
                    require(self.at(path).resolve(strict=True).is_relative_to(self.at(directory)),
                            "Metal runtime link escaped its approved directory")
                    runtime_files.append(path)
        for name in (*RUNTIME, *runtime_files, PYTHON, *(BASE / item for item in PACKAGE), *PLISTS):
            path = self.at(name)
            real = path.resolve(strict=True)
            require(real.is_relative_to(self.root), "manifest target escaped the filesystem")
            files[str(name)] = {"target": "/" + str(real.relative_to(self.root)), "sha256": backup.hash_file(real)}
        manifest = {"candidate_sha": CANDIDATE, "launcher_sha": LAUNCHER, "loaded_uuids": ids,
                    "rollback_uuids": old_ids, "metal_uuid": metal_id, "rollback_metal_uuid": self.data["old_metal"],
                    "verified_backup": {"path": str(BACKUP / backup.INVENTORY), "sha256": recovery.BACKUP_SHA},
                    "files": files, "candidate_kc_sha256": backup.hash_file(self.at(KC))}
        path = self.at(BASE / "manifest.json")
        write_json(path, manifest)
        self.report["manifest"] = self.data["manifest"] = backup.hash_file(path)
        self.save()

    def install(self, candidate, approved):
        with self.step("preflight"):
            self.host.boot(self.boot)
            self.host.ac()
            self.host.protections()
            self.fixed_live()
            old_ids = self.old_binary_uuids()
            self.host.loaded_kexts(old_ids)
            baseline_kc = self.host.kc_contents(self.at(KC))
            require(baseline_kc[ACCEL_ID] == old_ids[ACCEL_ID], "old kernel collection does not match old PhxAccel")
            recorder = self.host.recorder()
            require(all(recorder[key] == self.old["karakutu"][key]
                        for key in ("loaded", "disabled", "running", "watchdog_state")), "recorder state differs from backup")
            trial_jobs = {job: self.host.job(job) for job in TRIAL_JOBS}
            require(not any(state["loaded"] for state in trial_jobs.values()), "trial launchd job already loaded")
            shutdown = self.host.command("/usr/bin/pgrep", "-x", "shutdown", check=False)
            require(shutdown.returncode == 1, "shutdown is active or could not be checked")
            environment = self.host.command(backup.LAUNCHCTL, "getenv", "NVMTL_ENABLE", check=False)
            require(environment.returncode in (0, 1) and not environment.stdout, "global Metal override is active")
            require(not any(present(self.at(p)) for p in (BASE, STATE, *PLISTS)), "trial installation already exists")
            require(not any(present(self.at(p)) for p in (
                Path("/Users/Shared/gpu/phxboot-desktop-once"), Path("/Users/Shared/gpu/phxboot-daily-next"),
                Path("/private/var/db/phxboot.pending"), Path("/private/var/db/phxguard.armed"))),
                "legacy GPU request already exists")
        with self.step("stage"):
            self.archive_untouched_preparation()
            self.work.mkdir(mode=0o700)
            self.point.mkdir(mode=0o700)
            self.data = {"candidate": CANDIDATE, "inventory": recovery.BACKUP_SHA, "disk": self.disk_identity,
                         "install_boot": self.boot, "old_ids": old_ids,
                         "old_metal": self.host.binary_uuid(self.at(METAL / DRIVER)),
                         "recorder": recorder, "trial_jobs": trial_jobs, "touched": []}
            self.save("preparing")
            stage, ids, metal_id, metal_sha = self.build_private(candidate, approved)
        with self.step("efi-preflight"):
            with self.esp(True):
                with self.step("efi-preflight"):
                    require(matches(self.point / EFI, self.old["files"][str(EFI)]), "active EFI baseline differs")
                    self.host.lint(self.point / EFI / "config.plist")
                    esp_before = backup.tree_inventory(self.point)
        with self.step("preflight"):
            self.host.boot(self.boot)
            self.host.ac()
            self.check_markers()
        self.save("installing")
        try:
            with self.step("recorder"):
                self.record_target("recorder")
                self.host.stop_recorder()
                self.host.recorder_isolated(recorder["watchdog_state"])
            with self.step("kernel"):
                self.replace("accel", self.at(ACCEL), stage / ACCEL.name, self.old_entry(ACCEL))
                temp_kc = self.work / KC.name
                self.host.make_kc(temp_kc)
                require(self.host.kc_contents(temp_kc) == dict(baseline_kc, **{ACCEL_ID: ids[ACCEL_ID]}),
                        "candidate kernel collection entries differ")
                temp_kc.chmod(int(self.old_entry(KC)["."]["mode"], 8))
                self.replace("kc", self.at(KC), temp_kc, self.old_entry(KC))
                require(self.host.kc_contents(self.at(KC))[ACCEL_ID] == ids[ACCEL_ID],
                        "published kernel collection does not match candidate")
            with self.step("metal"):
                self.replace("metal", self.at(METAL), self.work / METAL.name, self.old_entry(METAL))
                self.install_package(stage, ids, old_ids, metal_id, metal_sha, approved)
            with self.step("services"):
                self.record_target("trial")
                self.trusted_trial("install")
            with self.step("efi"):
                with self.esp(False):
                    with self.step("efi"):
                        require(backup.tree_inventory(self.point) == esp_before, "EFI changed before approved write")
                        config = self.point / EFI / "config.plist"
                        require(matches(config, {".": self.old["files"][str(EFI)]["config.plist"]}),
                                "EFI config changed")
                        self.replace("bringup", self.point / BRINGUP, stage / BRINGUP.name,
                                     self.old_entry(BRINGUP), fat=True)
                        require(self.validate_kext(self.point / BRINGUP, "org.drip.PhxBringup", "PhxBringup", False)
                                == ids["org.drip.PhxBringup"], "published EFI kext identity differs")
                        require(matches(config, {".": self.old["files"][str(EFI)]["config.plist"]}),
                                "EFI config changed")
                        self.host.lint(config)
                        self.verify_esp_scope(esp_before)
            with self.step("verify-install"):
                self.host.boot(self.boot)
                self.check_markers()
                self.host.recorder_isolated(recorder["watchdog_state"])
                self.save("installed")
            self.report["state"] = "kuruldu, GPU kapalı"
        except Exception:
            try:
                self.revert(same_boot=True)
            except Exception:
                self.report["rollback"] = "kurtarma gerekli"
                self.save("recovery-required")
            raise

    def verify_esp_scope(self, before):
        _, retired = self.sides(BRINGUP)
        permitted = (str(BRINGUP), str(retired))

        def outside_install(entries):
            return {name: values for name, values in entries.items()
                    if not any(name == subtree or name.startswith(subtree + "/") for subtree in permitted)}

        require(outside_install(backup.tree_inventory(self.point)) == outside_install(before),
                "EFI changed outside the approved PhxBringup scope")

    def trusted_trial(self, action, *args):
        path = self.at(BASE / "manifest.json")
        require(plain(path) and backup.hash_file(path) == self.data["manifest"], "installed manifest differs")
        for name in ("trial.py", "layout.py"):
            require(backup.hash_file(self.at(BASE / name)) == PINNED[name], "installed launcher differs")
        self.host.run_trial(action, *args)

    def arm(self):
        with self.step("verify-off"):
            require(self.data["phase"] == "installed" and self.boot != self.data["install_boot"],
                    "arm is unavailable in this installation phase")
            self.host.boot(self.boot)
            self.host.ac()
            self.check_markers()
            self.host.recorder_isolated(False)
            manifest = json.loads(read_file(self.at(BASE / "manifest.json")))
            require(backup.hash_file(self.at(KC)) == manifest["candidate_kc_sha256"], "published kernel collection differs")
            self.host.loaded_kexts(manifest["loaded_uuids"])
            self.host.verify_signature(self.at(METAL))
            self.trusted_trial("verify-off")
        with self.step("arm"):
            self.data["arm_boot"] = self.boot
            self.save("arming")
            try:
                self.trusted_trial("arm", str(LIMIT))
                result = self.host.command(backup.NV, "phxfb-boot").stdout.split()
                require(result == [b"phxfb-boot", b"1"], "arming readback is uncertain")
            except Exception:
                self.save("arm-uncertain")
                raise
            self.save("armed")
            self.report["state"] = "tek deneme hazır, yeniden başlatma ayrı işlem"

    def cancel(self):
        with self.step("cancel-arm"):
            require(self.data["phase"] in (*UNCERTAIN_ARM, "armed")
                    and not present(self.at(STATE / "attempt.json")), "arm cannot be canceled in this phase")
            self.host.require_gpu_off(self.boot)
            self.private(self.at(STATE))
            self.save("arm-canceling")
            self.at(STATE / "request.json").unlink(missing_ok=True)
            backup.sync_dir(self.at(STATE))
            self.host.cancel_arm()
            self.save("arm-canceled")
            self.report["state"] = "tek deneme isteği iptal edildi, NVRAM arması yok"

    def restore_target(self, key, path, name=None):
        if key not in self.data["touched"]:
            return
        fresh, retired = self.sides(path)
        if name is not None:
            baseline = self.old_entry(name)
            if present(retired):
                require(matches(retired, baseline), "retired target differs from verified backup")
                remove(path)
                os.rename(retired, path)
            elif not matches(path, baseline):
                saved = self.saved / name if name == BRINGUP else self.saved / "rootfs" / str(name).lstrip("/")
                remove(fresh)
                if name == BRINGUP:
                    self.host.copy_fat(saved, fresh)
                else:
                    self.host.copy(saved, fresh, False)
                require(matches(fresh, baseline), "rollback staging differs from verified backup")
                self.host.sync()
                remove(path)
                os.rename(fresh, path)
            require(matches(path, baseline), "old target cannot be verified")
            if name != BRINGUP:
                self.host.restore_flags(path, baseline)
        else:
            if key == "state" and present(path) and not present(self.work / "trial-evidence"):
                self.host.copy(path, self.work / "trial-evidence")
            remove(path)
        remove(fresh)
        self.host.sync()

    def verify_old(self):
        for path in (ACCEL, KC, METAL):
            require(matches(self.at(path), self.old_entry(path)), "restored file differs from verified backup")
        require(self.host.kc_contents(self.at(KC))[ACCEL_ID] == self.data["old_ids"][ACCEL_ID],
                "restored kernel collection does not match old PhxAccel")
        self.host.verify_signature(self.at(METAL))
        require(self.host.binary_uuid(self.at(METAL / DRIVER)) == self.data["old_metal"], "restored Metal UUID differs")

    def restore_recorder(self):
        saved = self.data["recorder"]
        self.host.restore_job(backup.KARAKUTU, {key: saved[key] for key in ("loaded", "disabled")})
        for _ in range(20):
            state = self.host.recorder()
            if state["running"] == saved["running"]:
                return
            backup.sleep(0.25)
        raise backup.BackupError("recorder running state differs after restore")

    def finish_services(self):
        if "trial" in self.data["touched"] and present(self.at(STATE / "rollback.json")):
            self.trusted_trial("restore")
            for job, saved in self.data["trial_jobs"].items():
                self.host.restore_job(job, saved)
        require(matches(self.at(ALLOW), self.old_entry(ALLOW)), "allow-list rollback differs")
        if "recorder" in self.data["touched"]:
            self.restore_recorder()
        self.restore_target("state", self.at(STATE))
        for index, path in enumerate(PLISTS):
            self.restore_target("plist" + str(index), self.at(path))
        self.restore_target("package", self.at(BASE))
        self.check_markers()
        self.host.boot(self.boot)
        self.save("restored")

    def revert(self, same_boot=False):
        with self.step("rollback"):
            allowed = ("preparing", "installing", "installed", "armed", "arm-canceled", "recovery-required",
                       "reverting", "rolled-back")
            phase = self.data["phase"]
            require(phase in allowed or (phase in UNCERTAIN_ARM and self.boot != self.data["arm_boot"]),
                    "rollback is unavailable in this installation phase")
            if self.data["phase"] == "rolled-back":
                self.report["state"] = "eski dosyalar doğrulandı, servisler bekliyor"
                return
            self.host.boot(self.boot)
            self.save("reverting")
            if "trial" in self.data["touched"] and present(self.at(STATE / "rollback.json")):
                self.trusted_trial("deactivate")
            for key, name in (("kc", KC), ("accel", ACCEL), ("metal", METAL)):
                self.restore_target(key, self.at(name), name)
            self.verify_old()
            self.report["rollback"] = "eski Data dosyaları doğrulandı"
            if "bringup" in self.data["touched"]:
                with self.esp(False, allow_existing=True):
                    config = self.point / EFI / "config.plist"
                    require(matches(config, {".": self.old["files"][str(EFI)]["config.plist"]}),
                            "EFI config differs during rollback")
                    self.restore_target("bringup", self.point / BRINGUP, BRINGUP)
                    self.host.lint(config)
                    self.host.lint(self.point / BRINGUP / "Contents/Info.plist")
                    require(self.host.binary_uuid(self.point / BRINGUP / "Contents/MacOS/PhxBringup")
                            == self.data["old_ids"]["org.drip.PhxBringup"], "restored EFI UUID differs")
            else:
                device, identity = self.disk
                self.report["esp"] = "ayrıldığı doğrulanmadı"
                entry = self.host.esp_state(device, identity, self.point)
                if entry is None or entry[0] == str(self.point):
                    self.host.detach_internal(device, identity, self.point)
                    self.report["esp"] = "ayrıldı"
                else:
                    self.report["esp"] = "başka noktada bağlı"
            self.data["rollback_boot"] = self.boot
            self.save("rolled-back")
            self.report["rollback"] = "eski dosyalar doğrulandı"
            if same_boot:
                self.host.loaded_kexts(self.data["old_ids"])
                self.finish_services()
                self.report["rollback"] = "eski dosyalar ve servisler doğrulandı"
            self.report["state"] = "eski dosyalar doğrulandı" if same_boot else "eski dosyalar doğrulandı, servisler bekliyor"

    def restore(self):
        with self.step("restore"):
            require(self.data["phase"] in ("rolled-back", "restoring")
                    and self.boot != self.data["rollback_boot"], "restore requires a new GPU-off boot of the old set")
            self.host.boot(self.boot)
            self.host.loaded_kexts(self.data["old_ids"])
            self.verify_old()
            require(self.host.esp_state(*self.disk, self.point) is None, "EFI partition is not detached")
            self.report["esp"] = "ayrıldı"
            self.save("restoring")
            self.finish_services()
            self.report["rollback"] = "eski dosyalar ve servisler doğrulandı"
            self.report["state"] = "eski kurulum geri yüklendi, GPU kapalı"

    def execute(self, action, candidate, expected, target_uuid, install_boot):
        try:
            with self.step("preflight"):
                require(action in ACTIONS, "unknown installation action")
                target_uuid = recovery.identifier(target_uuid)
                install_boot = recovery.identifier(install_boot)
                self.boot = self.host.current_boot()
                if action == "install":
                    require(self.boot == install_boot and self.boot != recovery.BACKUP_BOOT,
                            "unapproved post-rehearsal installation boot")
                if action == "cancel-arm":
                    # A damaged backup must not prevent clearing an arm on the verified live Data volume.
                    with self.lock(check_backup_path=False):
                        self.load()
                        identity = self.online_identity(self.host.resolve_data(target_uuid))
                        require(self.data["disk"] == identity and self.data["install_boot"] == install_boot,
                                "installation journal and selected system differ")
                        self.cancel()
                        return self.report
                with recovery.Recovery(self.host, self.owner).validated_target(target_uuid, exclusive=True) as plan:
                    self.bind_target(plan)
                    if action == "install":
                        with self.step("candidate"):
                            approved = receipt(candidate / "receipt.json", expected)
                        self.install(candidate, approved)
                    else:
                        self.load()
                        require(self.data["disk"] == self.disk_identity and self.data["install_boot"] == install_boot,
                                "installation journal and selected system differ")
                        if action == "revert":
                            self.revert(same_boot=self.boot == self.data["install_boot"])
                        elif action == "restore":
                            self.restore()
                        else:
                            self.arm()
        except Exception as error:
            failure(self.report, "preflight", error)
            self.report["state"] = "başarısız"
            if self.data.get("phase") in UNCERTAIN_ARM:
                self.report["rollback"] = "arm durumunu iptal eylemiyle doğrulayın"
            elif self.data.get("phase") in ("installing", "reverting", "recovery-required", "restoring"):
                if self.report["rollback"] == "eski Data dosyaları doğrulandı":
                    self.report["rollback"] += ", EFI kurtarma gerekli"
                else:
                    self.report["rollback"] = "kurtarma gerekli"
        return self.report


def screen(result):
    return "\n".join((
        "Durum: " + result["state"],
        "Envanter SHA-256: " + result["inventory"],
        "Manifest SHA-256: " + result["manifest"],
        "Adım: " + result.get("error_step", "tamamlandı"),
        "Hata kategorisi: " + result.get("error", EMPTY),
        "Geri alma: " + result["rollback"],
        "EFI: " + result["esp"],
    ))


def seal_button(receipt_path, helper_commit, target_uuid, install_boot, destination):
    """Render the reviewed template using the separately approved candidate receipt."""
    require(SHA1.fullmatch(helper_commit), "missing reviewed helper commit")
    target_uuid, install_boot = recovery.identifier(target_uuid), recovery.identifier(install_boot)
    require(install_boot != recovery.BACKUP_BOOT, "fresh post-rehearsal boot UUID required")
    root = Path(__file__).resolve().parent
    receipt_sha = digest(read_file(receipt_path, 65536))
    receipt(receipt_path, receipt_sha)
    replacements = {
        "__HELPER_COMMIT_SHA__": helper_commit,
        "__TARGET_DATA_UUID__": target_uuid,
        "__INSTALL_BOOT_UUID__": install_boot,
        "__PINNED_CLT_LAUNCH__": shlex.quote(recovery.clt_launch()),
        "__CANDIDATE_RECEIPT_SHA256__": receipt_sha,
        "__INSTALL_SHA256__": digest((root / "install_pr1.py").read_bytes().rstrip(b"\n")),
        "__BACKUP_CODE_SHA256__": digest((root / "backup_pr1.py").read_bytes().rstrip(b"\n")),
        "__RECOVERY_CODE_SHA256__": digest((root / "revert_pr1.py").read_bytes().rstrip(b"\n")),
    }
    text = (root / "Kur-PR1.command").read_text()
    for placeholder, value in replacements.items():
        require(text.count(placeholder) == 1, "launcher template differs")
        text = text.replace(placeholder, value)
    with destination.open("x") as stream:
        stream.write(text)
        os.fchmod(stream.fileno(), 0o755)
    return receipt_sha, digest(text.encode())


def main():
    if len(sys.argv) == 7 and sys.argv[1] == "seal-button":
        receipt_path, helper, target_uuid, install_boot, destination = sys.argv[2:]
        receipt_sha, button_sha = seal_button(Path(receipt_path).resolve(strict=True), helper, target_uuid,
                                              install_boot, Path(destination))
        print("Receipt SHA-256", receipt_sha)
        print("Button SHA-256", button_sha)
        root = Path(__file__).resolve().parent
        for filename in ("install_pr1.py", "backup_pr1.py", "revert_pr1.py"):
            print(filename, "SHA-256", digest((root / filename).read_bytes().rstrip(b"\n")))
        return

    def interrupt(signum, _frame):
        signal.signal(signum, signal.SIG_IGN)
        raise backup.BackupError("installation interrupted")

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    os.umask(0o077)
    if sys.platform != "darwin" or os.geteuid() != 0 or len(sys.argv) != 6:
        result = {"state": "başlatılmadı", "inventory": EMPTY, "manifest": EMPTY, "rollback": EMPTY,
                  "esp": EMPTY, "error_step": "approval", "error": "local macOS administrator approval required"}
    else:
        action, source, expected, target_uuid, install_boot = sys.argv[1:]
        host = Host()
        host.verify_clt()
        result = Installer(host).execute(action, Path(source), expected, target_uuid, install_boot)
    print(screen(result), flush=True)


if __name__ == "__main__":
    main()
