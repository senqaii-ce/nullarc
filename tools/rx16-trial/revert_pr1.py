"""Read-only rehearsal and shared target verification for RX16 PR1 rollback."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import stat
import sys
from xml.parsers.expat import ExpatError

import backup_pr1 as backup

BACKUP_BOOT = "ADA99E49-4CE1-447C-B65A-B6A3F3F66F4C"
BACKUP_SHA = "bebc45495f41029d2507935baddbbd9c1c6a58c688471a45972928268be773da"
BACKUP_PATH = str(backup.ROLLBACK / ("PR1-" + BACKUP_BOOT[:8])).lstrip("/")
LIVE_DATA = Path("/System/Volumes/Data")
CLT_ENTRY = Path("/Library/Developer/CommandLineTools/usr/bin/python3")
CLT_REAL = Path("/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9")
CLT_SHA = "bdea59019a38eb6600cc9e71e984a97fedadc406448431281e7657030f54987e"
CLT_PKG = "com.apple.pkg.CLTools_Executables"
CLT_VERSION = "26.6.0.0.1781586589"
VOLUMES = Path("/Volumes")
KC = "Library/KernelCollections/AuxiliaryKernelExtensions.kc"
ACCEL = "Library/Extensions/PhxAccel.kext"
METAL = backup.PLUGIN_HOME.lstrip("/") + "/NVMTLDriver.bundle"
RUNTIME = backup.PLUGIN_HOME + "/nvmtl"
ALLOW = "/Library/GPUBundles/nvmtl-allow.txt"
EFI = "EFI/OCT-SLEEP"
CONFIG = EFI + "/config.plist"
BRINGUP = EFI + "/Kexts/PhxBringup.kext"
OLD_ID = {"org.drip.PhxBringup": "93DC2ED8", "com.luuumi.PhxAccel": "D2158575"}
TARGETS = {
    "PhxAccel": "/" + ACCEL,
    "AuxKC": "/" + KC,
    "Metal": "/" + METAL,
    "MetalRuntime": RUNTIME,
    "AllowList": ALLOW,
    "MetalBundleLink": backup.LINKS[0],
    "MetalRuntimeLink": backup.LINKS[1],
    **{Path(name).stem: name for name in backup.PLISTS},
    **{Path(name).name: name for name in backup.SCRIPTS},
}
LEGACY_REQUESTS = ("/Users/Shared/gpu/phxboot-desktop-once", "/Users/Shared/gpu/phxboot-daily-next",
                   "/private/var/db/phxboot.pending", "/private/var/db/phxguard.armed",
                   "/private/var/db/nullarc-pr1-trial/request.json")
DEVICE = re.compile(r"disk[0-9]+(?:s[0-9]+)*")
SHA = re.compile(r"[a-f0-9]{64}")
UUID_PATTERN = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
EFI_SLOT = re.compile(r"EFI/[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*/config\.plist")
KC_SOURCE = re.compile(r"Library/KernelCollections/[A-Za-z0-9_.-]+\.kc")
FLAG_ARGS = re.compile(r"(?:-phx(?:fb|debug)|phx(?:fb(?:-boot)?|debug|hold)=[0-9]+)")
KEXT_EXEC = {"/" + ACCEL: ("Contents/MacOS/PhxAccel", "D2158575"),
             "/" + METAL: ("Contents/MacOS/NVMTLDriver", "2CA863F6")}

require = backup.require


def identifier(value):
    require(isinstance(value, str) and UUID_PATTERN.fullmatch(value), "UUID is absent or invalid")
    return value.upper()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def clt_launch():
    python = str(CLT_REAL)
    return (f'test "$(/usr/bin/shasum -a 256 {python} | /usr/bin/cut -d \' \' -f 1)" = {CLT_SHA} && '
            f'/usr/sbin/pkgutil --pkg-info {CLT_PKG} | /usr/bin/grep -Fqx {shlex.quote("version: " + CLT_VERSION)} && '
            f'exec /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin {python} -I -S -B -X utf8 -c')


def input_file(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "invalid verification input file")
        data = stream.read(limit + 1)
        require(len(data) <= limit, "verification input is too large")
        return data


def file_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def path_field(path):
    value = str(path)
    require(value.isprintable() and len(value) <= 1024, "invalid mount path")
    return value


def private_directory(path, owner):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid) == owner
            and stat.S_IMODE(info.st_mode) == 0o700, "backup directory is not private")


def inventory_core(entries):
    return {path: {key: val for key, val in row.items() if key not in ("st_flags", "st_flag_names")}
            for path, row in entries.items()}


def check_tree(path, expected, message):
    require(backup.tree_inventory(path) == inventory_core(expected), message)


def read_provenance(raw, approved_sha, running):
    """Read operator-reviewed, current-boot source evidence. No inference from matching kext hashes."""
    if not raw:
        require(not approved_sha, "approved boot evidence is missing")
        return {}
    require(SHA.fullmatch(approved_sha) and sha256(raw) == approved_sha, "boot evidence digest differs")
    data = json.loads(raw)
    require(isinstance(data, dict) and not data.keys() - {"boot_uuid", "system_uuid", "data_uuid", "efi", "kc"}
            and identifier(data["boot_uuid"]) == running["boot_uuid"]
            and identifier(data["system_uuid"]) == running["system_uuid"]
            and identifier(data["data_uuid"]) == running["data"]["uuid"], "boot evidence is from another environment")
    if "efi" in data:
        efi = data["efi"]
        require(set(efi) == {"volume_uuid", "config", "bringup", "observation_sha256"}
                and EFI_SLOT.fullmatch(efi["config"]) and SHA.fullmatch(efi["observation_sha256"])
                and efi["bringup"] == str(Path(efi["config"]).parent / "Kexts/PhxBringup.kext")
                and identifier(efi["volume_uuid"]) == running["data"]["esp_uuid"], "EFI boot evidence is ambiguous")
        efi["volume_uuid"] = identifier(efi["volume_uuid"])
    if "kc" in data:
        kc = data["kc"]
        require(set(kc) == {"volume_uuid", "path", "observation_sha256"} and KC_SOURCE.fullmatch(kc["path"])
                and SHA.fullmatch(kc["observation_sha256"]), "kernel collection boot evidence is ambiguous")
        kc["volume_uuid"] = identifier(kc["volume_uuid"])
    return data


class Host(backup.Host):
    def verify_clt(self):
        resolved = CLT_ENTRY.resolve(strict=True)
        require(resolved == CLT_REAL and Path(sys.executable).resolve(strict=True) == CLT_REAL,
                "Command Line Tools Python target differs")
        info = resolved.lstat()
        require(stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid) == (0, 0)
                and stat.S_IMODE(info.st_mode) == 0o755 and backup.hash_file(resolved) == CLT_SHA,
                "Command Line Tools Python digest or mode differs")
        receipt = self.command("/usr/sbin/pkgutil", "--pkg-info", CLT_PKG).stdout.decode().splitlines()
        require("package-id: " + CLT_PKG in receipt and "version: " + CLT_VERSION in receipt,
                "Command Line Tools receipt differs")

    def current_boot(self):
        return identifier(self.command(backup.SYSCTL, "-n", "kern.bootsessionuuid").stdout.decode().strip())

    def data_volumes(self):
        return self.disk_plist("apfs", "list", "-plist")["Containers"]

    def esp_for_store(self, store_device):
        store = self.disk_info(store_device)
        whole = store.get("ParentWholeDisk", "")
        require(re.fullmatch(r"disk[0-9]+", whole) and store.get("DeviceIdentifier") == store_device
                and store.get("Content") == "Apple_APFS" and store.get("Internal") is True,
                "APFS store is not a verified internal device")
        disks = self.disk_plist("list", "-plist", whole)["AllDisksAndPartitions"]
        parents = [disk for disk in disks if disk.get("DeviceIdentifier") == whole]
        require(len(parents) == 1, "APFS parent disk is ambiguous")
        partitions = [entry["DeviceIdentifier"] for entry in parents[0]["Partitions"] if entry.get("Content") == "EFI"]
        require(len(partitions) == 1 and DEVICE.fullmatch(partitions[0]), "sibling EFI partition is ambiguous")
        device, = partitions
        info = self.disk_info(device)
        require(info.get("DeviceIdentifier") == device and info.get("ParentWholeDisk") == whole
                and info.get("DeviceNode") == "/dev/" + device and info.get("Content") == "EFI"
                and info.get("Internal") is True, "sibling EFI identity differs")
        return device, identifier(info["DiskUUID"]), identifier(store["DiskUUID"])

    def resolve_data(self, wanted_uuid):
        wanted_uuid = identifier(wanted_uuid)
        # The APFS catalog uses APFSVolumeUUID. Disk Utility's per-volume info uses VolumeUUID.
        uuid_keys = ("APFSVolumeUUID", "VolumeUUID")
        matches = [(container, volume) for container in self.data_volumes() for volume in container["Volumes"]
                   if any(isinstance(value, str) and value.upper() == wanted_uuid
                          for value in (volume.get(key) for key in uuid_keys))]
        require(len(matches) == 1, "approved Data UUID was absent or ambiguous")
        container, volume = matches[0]
        require(all(identifier(volume[key]) == wanted_uuid for key in uuid_keys if key in volume),
                "APFS catalog UUID fields disagree")
        device = volume["DeviceIdentifier"]
        require(DEVICE.fullmatch(device) and "Data" in volume.get("Roles", ()), "approved UUID is not a Data volume")
        info = self.disk_info(device)
        mount = Path(info.get("MountPoint", ""))
        require(info.get("DeviceIdentifier") == device and info.get("Internal") is True
                and info.get("FilesystemType") == "apfs" and identifier(info["VolumeUUID"]) == wanted_uuid
                and info.get("APFSContainerReference") == container["ContainerReference"]
                and (mount == LIVE_DATA or mount.parent == VOLUMES)
                and path_field(mount) and not mount.is_symlink() and self.mounted_at(device, mount, "apfs"),
                "approved Data volume is not mounted at a verified path")
        stores = container["PhysicalStores"]
        require(len(stores) == 1 and DEVICE.fullmatch(stores[0]["DeviceIdentifier"]), "APFS physical store is ambiguous")
        esp, esp_uuid, store_uuid = self.esp_for_store(stores[0]["DeviceIdentifier"])
        require(store_uuid == identifier(stores[0]["DiskUUID"]), "APFS physical store UUID differs")
        return {"uuid": wanted_uuid, "group_uuid": identifier(info["APFSVolumeGroupID"]),
                "store_uuid": store_uuid, "esp_uuid": esp_uuid, "esp_device": esp, "mount": mount}

    def mounted_at(self, device, point, fstype):
        # os.path.ismount is False for /System/Volumes/Data: it shares st_dev with /System/Volumes.
        node, target = "/dev/" + device, str(point)
        rows = [row for row in os.fsdecode(self.command(backup.MOUNT).stdout).splitlines()
                if row.split(None, 1)[:1] == [node] or f" on {target} (" in row]
        match = re.fullmatch(re.escape(node) + r" on (/.+) \(([^()]*)\)", rows[0]) if len(rows) == 1 else None
        return bool(match and match[1] == target and match[2].split(",")[0].strip() == fstype)

    def running(self):
        boot_uuid = self.current_boot()
        self.boot(boot_uuid)
        root = self.disk_info("/")
        data = self.disk_info(LIVE_DATA)
        require(root.get("MountPoint") == "/" and data.get("MountPoint") == str(LIVE_DATA)
                and root.get("APFSContainerReference") == data.get("APFSContainerReference"),
                "running APFS volume group was not verified")
        running_data = self.resolve_data(data["VolumeUUID"])
        system_group = identifier(root["APFSVolumeGroupID"])
        require(running_data["mount"] == LIVE_DATA and running_data["group_uuid"] == system_group,
                "running System and Data are not the same APFS group")
        require(not any(os.path.lexists(LIVE_DATA / name.lstrip("/")) for name in LEGACY_REQUESTS),
                "running environment has an armed request")
        return {"boot_uuid": boot_uuid, "system_uuid": identifier(root["VolumeUUID"]),
                "group_uuid": system_group, "data": running_data, "kexts": self.running_kexts(),
                "gpu_args": self.gpu_boot_args()}

    def running_kexts(self):
        text = self.command("/usr/bin/kmutil", "showloaded").stdout.decode()
        result = {}
        for name in OLD_ID:
            rows = [line for line in text.splitlines() if name in line.split()]
            identifiers = UUID_PATTERN.findall(rows[0]) if len(rows) == 1 else []
            result[name] = identifier(identifiers[0]) if len(identifiers) == 1 else "belirlenemedi"
        return result

    def gpu_boot_args(self):
        result = self.command(backup.IOREG, "-a", "-r", "-p", "IODeviceTree", "-n", "chosen", "-d", "1",
                              check=False)
        if result.returncode:
            return "belirlenemedi"
        try:
            nodes = plistlib.loads(result.stdout)
        except (plistlib.InvalidFileException, ExpatError):
            return "belirlenemedi"
        if isinstance(nodes, dict):
            nodes = [nodes]
        if not isinstance(nodes, list):
            return "belirlenemedi"
        values = [node["boot-args"] for node in nodes if isinstance(node, dict) and "boot-args" in node]
        if len(values) != 1:
            return "belirlenemedi"
        value = values[0]
        if isinstance(value, bytes):
            value = value.rstrip(b"\0").decode("ascii", "replace")
        if not isinstance(value, str):
            return "belirlenemedi"
        return " ".join(arg for arg in value.split() if FLAG_ARGS.fullmatch(arg)) or "yok"

    def esp_readonly_mount(self, volume):
        device = volume["esp_device"]
        info = self.disk_info(device)
        require(identifier(info["DiskUUID"]) == volume["esp_uuid"], "EFI partition UUID changed")
        reported = info.get("MountPoint", "")
        require(isinstance(reported, str), "invalid EFI MountPoint")
        node = "/dev/" + device
        rows = [row for row in os.fsdecode(self.command(backup.MOUNT).stdout).splitlines()
                if row.split(None, 1)[:1] == [node]]
        require(len(rows) <= 1, "ambiguous EFI mount table")
        if not rows:
            require(not reported, "EFI MountPoint disagrees with mount table")
            return None
        match = re.fullmatch(re.escape(node) + r" on (/.+) \(([^()]*)\)", rows[0])
        require(match and (not reported or match[1] == reported), "EFI MountPoint disagrees with mount table")
        point = Path(path_field(match[1]))
        return point if ("read-only" in {flag.strip() for flag in match[2].split(",")}
                         and self.ismount(point) and self.readonly(point)) else None

    def binary_uuid(self, path):
        lines = self.command("/usr/bin/dwarfdump", "--uuid", path).stdout.decode().splitlines()
        matches = [line.split()[1] for line in lines if re.match(r"^UUID:\s+\S+\s+\(x86_64\)\s", line)]
        require(len(matches) == 1, "old target binary UUID was absent or ambiguous")
        return identifier(matches[0])


class Recovery:
    def __init__(self, host, owner=(0, 0)):
        self.host = host
        self.owner = owner

    @contextmanager
    def validated_target(self, data_uuid, exclusive=False):
        """Resolve by Data UUID and validate the inventory before yielding any restore paths."""
        volume = self.host.resolve_data(data_uuid)
        saved = volume["mount"] / BACKUP_PATH
        for directory in saved.parents:
            if directory == volume["mount"].parent:
                break
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner[0] and not info.st_mode & 0o022,
                    "backup has an unsafe parent directory")
        private_directory(saved.parent, self.owner)
        private_directory(saved, self.owner)
        path = saved.parent / ".backup.lock"
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as lock:
            info = os.fstat(lock.fileno())
            require(stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid) == self.owner
                    and stat.S_IMODE(info.st_mode) == 0o600, "backup lock is not private")
            fcntl.flock(lock.fileno(), (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            inventory_path = saved / backup.INVENTORY
            info = inventory_path.lstat()
            require(stat.S_ISREG(info.st_mode) and (info.st_uid, info.st_gid) == self.owner
                    and stat.S_IMODE(info.st_mode) == 0o600, "backup inventory is not private")
            raw = input_file(inventory_path, 64 * 1024 * 1024)
            require(sha256(raw) == BACKUP_SHA, "backup inventory digest differs")
            inventory = json.loads(raw)
            require(inventory["verified"] is True and inventory["esp_detached"] is True
                    and identifier(inventory["boot_uuid"]) == BACKUP_BOOT
                    and identifier(inventory["esp_disk_uuid"]) == volume["esp_uuid"],
                    "backup inventory and target EFI identity differ")
            files = {}
            for label, relative in TARGETS.items():
                source = saved / "rootfs" / relative.lstrip("/")
                check_tree(source, inventory["files"][relative], "backup file differs from inventory")
                files[label] = (source, volume["mount"] / relative.lstrip("/"))
            check_tree(saved / EFI, inventory["files"][EFI], "EFI backup differs from inventory")
            require(BRINGUP.removeprefix(EFI + "/") in inventory["files"][EFI], "EFI backup lacks PhxBringup")
            require(self.host.resolve_data(data_uuid) == volume, "target filesystem identity changed")
            yield {"volume": volume, "saved": saved, "inventory": inventory, "files": files}

    def baseline(self, plan):
        volume, files, inventory = plan["volume"], plan["files"], plan["inventory"]
        for label, (_, path) in files.items():
            check_tree(path, inventory["files"][TARGETS[label]], "live target differs from backup")
        for name, (exe, uuid) in KEXT_EXEC.items():
            path = volume["mount"] / name.lstrip("/") / exe
            require(self.host.binary_uuid(path).startswith(uuid), "old target binary UUID differs")
        for name in (*backup.DAILY_MARKERS, *backup.KARAKUTU_MARKERS):
            markers = inventory["daily_markers"] if name in backup.DAILY_MARKERS else inventory["karakutu"]["markers"]
            path = volume["mount"] / name.lstrip("/")
            expected = markers[name]
            require(os.path.lexists(path) == expected and (not expected or (path.is_file() and not path.is_symlink())),
                    "daily or recorder marker differs")
        require(all(inventory["daily_markers"][name] for name in backup.DAILY_MARKERS[:2]),
                "daily GPU block is absent")
        for name in LEGACY_REQUESTS:
            require(not os.path.lexists(volume["mount"] / name.lstrip("/")), "target has an armed request")
        point = self.host.esp_readonly_mount(volume)
        if point is not None:
            check_tree(point / EFI, inventory["files"][EFI], "live EFI differs from backup")
            require(self.host.binary_uuid(point / BRINGUP / "Contents/MacOS/PhxBringup").startswith("93DC2ED8"),
                    "old EFI kext UUID differs")
        return point

    def independence(self, running, plan, evidence, efi_point):
        target = plan["volume"]
        same_data = running["data"]["uuid"] == target["uuid"] or running["group_uuid"] == target["group_uuid"]
        relationships = {"data": "ortak" if same_data else "ayrı", "efi": "belirsiz", "kc": "belirsiz"}
        efi = evidence.get("efi")
        if efi:
            same_esp = efi["volume_uuid"] == target["esp_uuid"]
            shared = same_esp and (efi["config"].casefold() == CONFIG.casefold()
                                   or efi["bringup"].casefold() == BRINGUP.casefold())
            if shared:
                relationships["efi"] = "ortak"
            elif not same_esp:
                relationships["efi"] = "ayrı"
            elif efi_point is not None:
                config = efi_point / efi["config"]
                kext = efi_point / efi["bringup"]
                if (config.is_file() and kext.is_dir() and not config.is_symlink() and not kext.is_symlink()
                        and config.resolve().is_relative_to(efi_point) and kext.resolve().is_relative_to(efi_point)):
                    aliased = (file_identity(config) == file_identity(efi_point / CONFIG)
                               or file_identity(kext) == file_identity(efi_point / BRINGUP))
                    relationships["efi"] = "ortak" if aliased else "ayrı"
        kc = evidence.get("kc")
        if kc:
            if kc["volume_uuid"] == target["uuid"] and kc["path"].casefold() == KC.casefold():
                relationships["kc"] = "ortak"
            else:
                running_data = running["data"]
                volume = running_data if kc["volume_uuid"] == running_data["uuid"] else None
                if volume is not None:
                    source = volume["mount"] / kc["path"]
                    target_file = target["mount"] / KC
                    if source.is_file() and not source.is_symlink() and source.resolve().is_relative_to(volume["mount"]):
                        # Equal UUIDs and path aliases may still resolve to the same inode.
                        same_file = file_identity(source) == file_identity(target_file)
                        relationships["kc"] = "ortak" if same_file else "ayrı"
        if "ortak" in relationships.values():
            return "ortak bileşen var", relationships
        if "belirsiz" in relationships.values():
            return "kaynak belirsiz", relationships
        return "bağımsız", relationships

    def verify_only(self, data_uuid, evidence_bytes=b"", evidence_sha=""):
        result = {"state": "doğrulanamadı", "inventory": "yok", "classification": "belirsiz",
                  "step": "çalışan ortam", "error": "yok"}
        try:
            running = result["running"] = self.host.running()
            result["step"] = "yedek ve hedef"
            with self.validated_target(data_uuid) as plan:
                result["target"] = plan["volume"]
                result["inventory"] = BACKUP_SHA
                result["backup_path"] = plan["saved"]
                result["targets"] = plan["files"]
                result["step"] = "hedefin canlı dosyaları"
                point = self.baseline(plan)
                result["efi_baseline"] = point is not None
                result["step"] = "açılış kaynakları"
                evidence = read_provenance(evidence_bytes, evidence_sha, running)
                result["evidence"] = evidence
                result["classification"], result["relationships"] = self.independence(running, plan, evidence, point)
                require(self.host.current_boot() == running["boot_uuid"], "running boot changed during verification")
                require(self.host.resolve_data(data_uuid) == plan["volume"], "target filesystem identity changed")
                result["state"] = "yalnız doğrulandı"
                result["step"] = "tamamlandı"
        except Exception as error:
            result["state"] = "doğrulanamadı"
            result["classification"] = "belirsiz"
            result.pop("relationships", None)
            result.pop("evidence", None)
            result["error"] = str(error) if isinstance(error, backup.BackupError) else type(error).__name__
        return result


def screen(result):
    lines = [f"Durum: {result['state']}", f"Adım: {result['step']}", f"Hata kategorisi: {result['error']}",
             f"Envanter SHA-256: {result['inventory']}", f"Yedek açılış UUID: {BACKUP_BOOT}",
             f"Kurtarma bağımsızlığı: {result['classification']}"]
    if "running" in result:
        live = result["running"]
        lines.extend((f"Çalışan açılış UUID: {live['boot_uuid']}", f"Çalışan kök UUID: {live['system_uuid']}",
                      f"Çalışan Data UUID: {live['data']['uuid']}", f"Çalışan APFS grup UUID: {live['group_uuid']}",
                      f"Çalışan Data depo UUID: {live['data']['store_uuid']}",
                      f"Çalışan Data eş EFI UUID: {live['data']['esp_uuid']}",
                      "Çalışan GPU: kapalı", "Çalışan NVRAM arması: yok",
                      f"Çalışan GPU argümanları: {live['gpu_args']}"))
        lines.extend(f"Çalışan {label}: {ident}" for label, ident in live["kexts"].items())
    if "target" in result:
        target = result["target"]
        lines.extend((f"Hedef Data UUID: {target['uuid']}", f"Hedef APFS grup UUID: {target['group_uuid']}",
                      f"Hedef APFS depo UUID: {target['store_uuid']}", f"Hedef EFI UUID: {target['esp_uuid']}",
                      "Hedef bağlama noktası: " + path_field(target["mount"])))
        for label in ("PhxAccel", "AuxKC", "Metal"):
            source, destination = result["targets"][label]
            lines.append(f"{label}: {source} → {destination}")
        lines.append(f"PhxBringup: {result['backup_path'] / BRINGUP} → EFI {target['esp_uuid']} / {BRINGUP}")
        lines.append("Canlı EFI dosyası: " + ("eşleşti" if result.get("efi_baseline") else "salt okunur bağlı değil"))
    if "relationships" in result:
        lines.extend(f"Kaynak {label}: {status}" for label, status in result["relationships"].items())
        evidence = result["evidence"]
        if "efi" in evidence:
            item = evidence["efi"]
            lines.append(f"Çalışan EFI kaynağı: {item['volume_uuid']} / {item['config']} / {item['bringup']}")
        if "kc" in evidence:
            item = evidence["kc"]
            lines.append(f"Çalışan KC kaynağı: {item['volume_uuid']} / {item['path']}")
    return "\n".join(lines)


def seal_button(data_uuid, helper_sha, destination, evidence=None):
    data_uuid = identifier(data_uuid)
    require(re.fullmatch(r"[a-f0-9]{40}", helper_sha), "reviewed helper commit is invalid")
    root = Path(__file__).resolve().parent
    raw = input_file(evidence, 8192).rstrip(b"\n") if evidence is not None else b""
    if evidence is not None:
        require(raw and isinstance(json.loads(raw), dict), "invalid review evidence")
    replacements = {"__TARGET_DATA_UUID__": data_uuid, "__HELPER_COMMIT_SHA__": helper_sha,
                    "__PINNED_CLT_LAUNCH__": shlex.quote(clt_launch()),
                    "__PROVENANCE_SHA256__": sha256(raw) if raw else "",
                    "__REVERT_SHA256__": sha256((root / "revert_pr1.py").read_bytes().rstrip(b"\n")),
                    "__BACKUP_CODE_SHA256__": sha256((root / "backup_pr1.py").read_bytes().rstrip(b"\n"))}
    text = (root / "Geri-Al-PR1.command").read_text()
    for token, value in replacements.items():
        require(text.count(token) == 1, "rehearsal template differs")
        text = text.replace(token, value)
    with destination.open("x") as stream:
        stream.write(text)
        os.fchmod(stream.fileno(), 0o755)
    return sha256(text.encode())


def main():
    if len(sys.argv) in (5, 6) and sys.argv[1] == "seal-button":
        evidence = Path(sys.argv[5]) if len(sys.argv) == 6 else None
        print("Düğme SHA-256", seal_button(sys.argv[2], sys.argv[3], Path(sys.argv[4]), evidence))
        return
    if sys.platform != "darwin" or os.geteuid() != 0 or len(sys.argv) != 4:
        sys.exit(1)
    host = Host()
    host.verify_clt()
    print(screen(Recovery(host).verify_only(sys.argv[1], sys.argv[2].encode(), sys.argv[3])), flush=True)


if __name__ == "__main__":
    main()
