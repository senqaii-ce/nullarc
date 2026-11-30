"""Backup-only PR 1 payload. System commands are fixed; only the boot UUID is input."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import stat
import subprocess
import sys
import tempfile
from time import sleep
import uuid

ROLLBACK = Path("/private/var/root/nullarc-rollback")
DISKUTIL = "/usr/sbin/diskutil"
FSCK_MSDOS = "/sbin/fsck_msdos"
MOUNT = "/sbin/mount"
UMOUNT = "/sbin/umount"
SYSCTL = "/usr/sbin/sysctl"
NV = "/usr/sbin/nvram"
IOREG = "/usr/sbin/ioreg"
LAUNCHCTL = "/bin/launchctl"
ESP, STORE, WHOLE = "disk0s1", "disk0s2", "disk0"
KARAKUTU = "com.rx16.karakutu"
JOBS = ("local.phxboot", "local.phxguard", "local.phxwake", KARAKUTU,
        "com.rx16.cppc", "com.rx16.postbootcheck")
PLISTS = tuple(f"/Library/LaunchDaemons/{name}.plist" for name in JOBS)
SCRIPTS = ("/usr/local/libexec/rx16_karakutu.py", "/usr/local/libexec/rx16_cppc.sh",
           "/usr/local/libexec/rx16_postboot_check.py")
KARAKUTU_MARKERS = ("/usr/local/etc/rx16-noc6", "/usr/local/etc/rx16-wdt")
DAILY_MARKERS = tuple("/Users/Shared/gpu/" + name
                      for name in ("phxboot-off", "phxboot-daily-block", "phxboot-daily"))
PLUGIN_HOME = "/System/Library/CoreServices/CoreTypes.bundle/Contents/Library/PhxGPU"
LINKS = ("/Library/GPUBundles/NVMTLDriver.bundle", "/Library/GPUBundles/nvmtl")
REQUIRED = ("/Library/Extensions/PhxAccel.kext", "/Library/KernelCollections/AuxiliaryKernelExtensions.kc",
            PLUGIN_HOME + "/NVMTLDriver.bundle", PLUGIN_HOME + "/nvmtl",
            *LINKS, "/Library/GPUBundles/nvmtl-allow.txt", *PLISTS, *SCRIPTS, "/Users/Shared/gpu")
RESTORE_ORDER = [
    "Verify GPU-off and absence of NVRAM arming; deactivate the trial jobs.",
    "Restore the active EFI/OCT-SLEEP and its matching PhxAccel.kext and Aux KC.",
    "Restore the original Metal bundle, runtime, GPUBundles links, scripts and saved markers.",
    "Verify the rollback kext UUIDs on a GPU-off boot before restoring launchd and the Metal allow-list.",
    "Restore the recorder's recorded loaded and disabled state on the old set; verify its running state.",
]
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/private/var/root", "LC_ALL": "C"}
INVENTORY = "verified-inventory.json"
MOUNT_REFRESH_RETRIES = 5


class BackupError(RuntimeError):
    pass


class UncleanESP(BackupError):
    pass


def require(condition, reason):
    if not condition:
        raise BackupError(reason)


def validate_boot(value):
    identifier = str(uuid.UUID(value)).upper()
    require(value.upper() == identifier, "noncanonical boot UUID")
    return identifier


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sync_file(fd):
    if sys.platform == "darwin":
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    else:
        os.fsync(fd)


def write_inventory(directory, record):
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write((json.dumps(record, indent=2, sort_keys=True) + "\n").encode())
            stream.flush()
            sync_file(stream.fileno())
            os.replace(pending, directory / INVENTORY)
            sync_dir(directory)
        finally:
            if pending.exists():
                pending.unlink()


def hash_fd(fd):
    sha = hashlib.sha256()
    for block in iter(lambda: os.read(fd, 1024 * 1024), b""):
        sha.update(block)
    return sha.hexdigest()


def hash_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), "hash target is not a regular file")
        return hash_fd(fd)
    finally:
        os.close(fd)


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def tree_inventory(path):
    """Hash opaque file bytes and walk directories without following symlinks."""
    result = {}

    def inspect(parent, name, relative, device=None):
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        require(device is None or info.st_dev == device, "unexpected mounted subtree")
        entry = {"uid": info.st_uid, "gid": info.st_gid, "mode": f"{stat.S_IMODE(info.st_mode):04o}"}
        result[relative] = entry
        if stat.S_ISLNK(info.st_mode):
            entry.update(kind="link", target=os.readlink(name, dir_fd=parent))
        elif stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
            directory = stat.S_ISDIR(info.st_mode)
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
            try:
                require(fingerprint(os.fstat(fd)) == fingerprint(info), "source changed before reading")
                if directory:
                    entry["kind"] = "directory"
                    for child in sorted(os.listdir(fd)):
                        inspect(fd, child, str(Path(relative) / child), info.st_dev)
                else:
                    entry.update(kind="file", sha256=hash_fd(fd))
                require(fingerprint(os.fstat(fd)) == fingerprint(info), "source changed during reading")
            finally:
                os.close(fd)
        else:
            raise BackupError("unsupported special file in backup scope")
        require(fingerprint(os.stat(name, dir_fd=parent, follow_symlinks=False)) == fingerprint(info),
                "source changed during inventory")

    # The fixed source parents cannot be redirected through a symlink.
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in path.parent.parts[1:]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        inspect(fd, path.name, ".")
    finally:
        os.close(fd)
    return result


class Host:
    def command(self, *args, timeout=30, check=True):
        result = subprocess.run(tuple(map(str, args)), capture_output=True, timeout=timeout, env=ENV)
        require(not check or result.returncode == 0, f"{Path(args[0]).name} returned {result.returncode}")
        return result

    def disk_plist(self, *args):
        data = plistlib.loads(self.command(DISKUTIL, *args, timeout=75).stdout)
        require(isinstance(data, dict), "malformed Disk Utility reply")
        return data

    def boot(self, expected):
        output = self.command(SYSCTL, "-n", "kern.bootsessionuuid").stdout.decode().strip()
        require(validate_boot(output) == expected, "boot UUID changed or does not match")
        for name, present in (("PhxAMDFB", False), ("NMXAccel", False), ("IONDRVFramebuffer", True)):
            output = self.command(IOREG, "-r", "-c", name, "-d", "1").stdout
            require(bool(output.strip()) == present, f"GPU-off state was not confirmed ({name})")
        result = self.command(NV, "phxfb-boot", check=False)
        require(result.returncode != 0 and b"'phxfb-boot'" in result.stderr
                and b"data was not found" in result.stderr, "NVRAM arming absence was not confirmed")

    def disk_info(self, device):
        return self.disk_plist("info", "-plist", device)

    def esp_identity(self):
        boot = self.disk_info("/")
        ref = boot.get("APFSContainerReference", "")
        require(boot.get("MountPoint") == "/" and re.fullmatch(r"disk[0-9]+", ref),
                "boot APFS container could not be identified")
        containers = self.disk_plist("apfs", "list", "-plist", ref)["Containers"]
        require(len(containers) == 1 and containers[0]["ContainerReference"] == ref,
                "ambiguous boot APFS container")
        stores = containers[0]["PhysicalStores"]
        require(len(stores) == 1 and stores[0]["DeviceIdentifier"] == STORE,
                "boot APFS store is not the approved partition")
        source = self.disk_info(STORE)
        require(source.get("DeviceIdentifier") == STORE and source.get("ParentWholeDisk") == WHOLE
                and source.get("Content") == "Apple_APFS" and source.get("APFSContainerReference") == ref
                and source["DiskUUID"] == stores[0]["DiskUUID"], "APFS store identity mismatch")
        return self.check_esp(self.disk_info(ESP))

    @staticmethod
    def check_esp(info, identity=None):
        require(info.get("DeviceIdentifier") == ESP and info.get("ParentWholeDisk") == WHOLE
                and info.get("DeviceNode") == f"/dev/{ESP}" and info.get("Content") == "EFI"
                and info.get("Internal") is True, "EFI partition identity mismatch")
        disk_uuid = validate_boot(info["DiskUUID"])
        require(identity is None or disk_uuid == identity, "EFI partition changed")
        return disk_uuid

    def esp_mount_state(self, identity, private_point):
        device = f"/dev/{ESP}"
        for attempt in range(MOUNT_REFRESH_RETRIES + 1):
            info = self.disk_info(ESP)
            self.check_esp(info, identity)
            reported = info.get("MountPoint", "")
            require(isinstance(reported, str), "invalid EFI MountPoint in Disk Utility")
            rows = [line for line in os.fsdecode(self.command(MOUNT).stdout).splitlines()
                    if line.split(None, 1)[:1] == [device]]
            require(len(rows) <= 1, "multiple EFI mount table entries")
            if rows:
                break
            if not reported:
                require(not self.ismount(private_point), "private EFI mountpoint is still mounted")
                return None
            # Disk Arbitration can retain MountPoint briefly after a kernel unmount.
            require(attempt < MOUNT_REFRESH_RETRIES, "EFI MountPoint disagrees with the mount table")
            sleep(1)
        match = re.fullmatch(re.escape(device) + r" on (/.+) \(([^()]*)\)", rows[0])
        require(match, "unrecognized EFI mount table entry")
        point, flags = match.groups()
        require(not reported or reported == point, "EFI MountPoint disagrees with the mount table")
        return point, "read-only" in {flag.strip() for flag in flags.split(",")}

    def ismount(self, point):
        return os.path.ismount(point)

    def readonly(self, point):
        return bool(os.statvfs(point).f_flag & os.ST_RDONLY)

    def check_esp_clean(self):
        status = self.command(FSCK_MSDOS, "-q", f"/dev/{ESP}", timeout=75, check=False)
        if status.returncode:
            raise UncleanESP("EFI clean-unmount check did not pass")

    def mount_esp(self, point, identity):
        self.command(MOUNT, "-t", "msdos", "-o", "rdonly,nobrowse", f"/dev/{ESP}", point, timeout=90)
        require(self.esp_mount_state(identity, point) == (str(point), True)
                and self.ismount(point) and self.readonly(point),
                "read-only EFI mount could not be verified")

    def detach_esp(self, point, identity):
        for force in ((), ("-f",), None):
            entry = self.esp_mount_state(identity, point)
            if entry is None:
                return True
            if force is None or entry[0] != str(point):
                return False
            try:
                self.command(UMOUNT, *force, point, timeout=75, check=False)
            except subprocess.TimeoutExpired:
                continue
        return False

    def recorder(self):
        disabled = self.command(LAUNCHCTL, "print-disabled", "system").stdout
        match = re.search(rb'"com\.rx16\.karakutu"\s*=>\s*(disabled|enabled|true|false)\b', disabled)
        require(b"disabled services" in disabled and (match or KARAKUTU.encode() not in disabled),
                "recorder disabled state could not be read")
        job = self.command(LAUNCHCTL, "print", "system/" + KARAKUTU, check=False)
        require(job.returncode == 0 or (job.returncode == 113 and b"Could not find service" in job.stderr),
                "recorder load state could not be read")
        running = False
        if job.returncode == 0:
            state = re.search(rb"^\s*state = ([^\r\n]+)", job.stdout, re.M)
            require(state, "recorder running state could not be read")
            running = state[1].strip() == b"running"
        watchdog = self.command(SYSCTL, "-n", "debug.phx_wdt_state").stdout.strip()
        require(watchdog in (b"0", b"1"), "watchdog state could not be read")
        return {"disabled": bool(match and match[1] in (b"disabled", b"true")),
                "loaded": job.returncode == 0, "running": running, "watchdog_state": int(watchdog)}

    def copy(self, source, destination):
        # -P preserves links, -x avoids traversing other filesystems, -p retains ACLs and xattrs.
        self.command("/bin/cp", "-RpPx", source, destination, timeout=1800)

    def sync(self):
        os.sync()


class Backup:
    def __init__(self, host, root=Path("/"), owner=(0, 0)):
        self.host = host
        self.root = root
        self.owner = owner
        self.rollback = self.source(str(ROLLBACK))

    def source(self, path):
        return self.root / path.lstrip("/")

    def private_dir(self, path):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid) == self.owner
                and stat.S_IMODE(info.st_mode) == 0o700, "backup directory is not private")

    def backup_root(self):
        for path in (*reversed(self.rollback.parent.parents), self.rollback.parent):
            if path == self.root or self.root not in path.parents:
                continue
            info = path.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner[0] and not info.st_mode & 0o022,
                    "insecure backup parent")
        self.rollback.mkdir(mode=0o700, exist_ok=True)
        self.private_dir(self.rollback)

    def copy_verified(self, source, destination, kind):
        before = tree_inventory(source)
        require(before["."]["kind"] == kind, "unexpected source file type")
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.host.copy(source, destination)
        require(tree_inventory(destination) == before, "source and backup differ")
        require(tree_inventory(source) == before, "source changed while copied")
        return before

    def copy_sources(self, directory, record):
        recorder = record["karakutu"]
        markers = {}
        for name in (*REQUIRED, *KARAKUTU_MARKERS):
            source = self.source(name)
            if name in KARAKUTU_MARKERS:
                markers[name] = source.exists() or source.is_symlink()
                if not markers[name]:
                    continue
            if name in LINKS:
                kind = "link"
                expected = PLUGIN_HOME + "/" + Path(name).name
                require(source.is_symlink() and source.resolve(strict=True) == self.source(expected),
                        "Metal link does not resolve to the approved target")
            elif name.endswith((".kext", ".bundle", "/nvmtl", "/gpu")):
                kind = "directory"
            else:
                kind = "file"
            entries = self.copy_verified(source, directory / "rootfs" / name.lstrip("/"), kind)
            record["files"][name] = entries
        recorder["markers"] = markers
        recorder["plist_sha256"] = record["files"][PLISTS[JOBS.index(KARAKUTU)]]["."]["sha256"]
        recorder["script_sha256"] = record["files"][SCRIPTS[0]]["."]["sha256"]
        record["daily_markers"] = {name: self.source(name).exists() for name in DAILY_MARKERS}

    def collect(self, expected):
        self.host.boot(expected)
        self.backup_root()
        lock = self.rollback / ".backup.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.collect_locked(expected)
        finally:
            os.close(fd)

    def collect_locked(self, expected):
        name = f"PR1-{expected[:8]}"
        final = self.rollback / name
        require(not final.exists() and not final.is_symlink(), "backup for this boot already exists")
        working = Path(tempfile.mkdtemp(prefix=f".{name}.pending-", dir=self.rollback))
        self.private_dir(working)
        record = {"verified": False, "esp_detached": None, "boot_uuid": expected,
                  "esp": ESP, "files": {}, "restore_order": RESTORE_ORDER}
        write_inventory(working, record)
        point = working / ".esp"
        point.mkdir(mode=0o700)
        try:
            identity = self.host.esp_identity()
            record["esp_disk_uuid"] = identity
            record["karakutu"] = self.host.recorder()
            record["esp_detached"] = False
            record["esp_detached"] = self.host.esp_mount_state(identity, point) is None
            require(record["esp_detached"], "EFI partition already mounted")
            self.host.check_esp_clean()
            # Recheck both sources before attempting the mount. Only clean up
            # the private mountpoint after this process has attempted to mount.
            record["esp_detached"] = False
            require(self.host.esp_mount_state(identity, point) is None, "EFI partition appeared while checking")
            try:
                self.host.mount_esp(point, identity)
                source = point / "EFI/OCT-SLEEP"
                dest = working / "EFI/OCT-SLEEP"
                entries = self.copy_verified(source, dest, "directory")
                require(entries.get("config.plist", {}).get("kind") == "file", "active EFI config missing")
                record["files"]["EFI/OCT-SLEEP"] = entries
                self.copy_sources(working, record)
            finally:
                record["esp_detached"] = False
                record["esp_detached"] = self.host.detach_esp(point, identity)
            require(record["esp_detached"], "EFI detach could not be verified")
            point.rmdir()
            self.host.boot(expected)
            self.host.sync()
        except Exception as error:
            if isinstance(error, UncleanESP):
                record["esp_clean"] = False
            # Record only an error category. No command output or file contents.
            record["error"] = str(error) if isinstance(error, BackupError) else type(error).__name__
            write_inventory(working, record)
            return record, None
        os.rename(working, final)
        sync_dir(self.rollback)
        record["verified"] = True
        write_inventory(final, record)
        return record, hash_file(final / INVENTORY)


def screen(record, digest):
    if record["verified"] and digest:
        return f"Yedek doğrulandı. EFI bölümü ayrıldı.\nSHA-256: {digest}"
    if record.get("esp_clean") is False:
        return "Yedek alınmadı: EFI bölümü temiz kapatılmamış. Batuhan’a bildirin."
    if record["esp_detached"] is True:
        return "Yedek doğrulanamadı. EFI bölümü ayrıldı."
    if record["esp_detached"] is None:
        return "Yedek doğrulanamadı. EFI bölümü bağlanmadı."
    return "Yedek doğrulanamadı. EFI bölümünün ayrıldığını doğrulayamadık. Batuhan’a bildirin."


def main():
    def interrupt(signum, _frame):
        signal.signal(signum, signal.SIG_IGN)
        raise BackupError("backup interrupted")

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, interrupt)
    os.umask(0o077)
    record = {"verified": False, "esp_detached": None}
    digest = None
    try:
        require(sys.platform == "darwin" and os.geteuid() == 0 and len(sys.argv) == 2,
                "local macOS administrator approval required")
        record, digest = Backup(Host()).collect(validate_boot(sys.argv[1]))
    except (BackupError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    # Return status through text so AppleScript does not discard normal failure details.
    print(screen(record, digest), flush=True)


if __name__ == "__main__":
    main()
