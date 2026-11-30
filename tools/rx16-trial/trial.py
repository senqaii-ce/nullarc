#!/Library/Developer/CommandLineTools/usr/bin/python3
"""Local RX16 trial. Only the arm command writes a positive NVRAM arming."""
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid

from layout import check_layout

BASE = Path("/Library/NullarcTrial")
STATE = Path("/private/var/db/nullarc-pr1-trial")
ALLOW = Path("/Library/GPUBundles/nvmtl-allow.txt")
DAILY = Path("/Users/Shared/gpu")
JOBS = Path("/Library/LaunchDaemons")
REPORTS = Path("/Library/Logs/DiagnosticReports")
LAUNCHCTL = "/bin/launchctl"
NVRAM = "/usr/sbin/nvram"
SYSCTL = "/usr/sbin/sysctl"
IOREG = "/usr/sbin/ioreg"
PGREP = "/usr/bin/pgrep"
SHUTDOWN = "/sbin/shutdown"
PYTHON = "/Library/Developer/CommandLineTools/usr/bin/python3"
BOOT = "local.nullarc.pr1-trial"
TIMER = BOOT + ".timer"
LEGACY = ("local.phxboot", "local.phxguard", "local.phxwake")
LEGACY_WRITERS = r"(/Users/Shared/gpu/(phxboot[.]sh|phxguard[.]py|phxwake|[^ ]*recorder)|/usr/local/libexec/phxwaked)"
OBSOLETE = (DAILY / "phxboot-desktop-once", DAILY / "phxboot-daily-next",
            Path("/private/var/db/phxboot.pending"), Path("/private/var/db/phxguard.armed"))
CANDIDATE = "2e7df0db0a8cbd678f756ab7f86050d14f24a425"
REQUIRED = ("trial.py", "layout.py", "bringup5.sh", "phxctl/phxctl", "phxctl/mesboot",
            "fw/psp_13_0_4_toc.bin", "fw/gc_11_0_1_pfp.bin", "fw/gc_11_0_1_me.bin",
            "fw/gc_11_0_1_mec.bin", "fw/sdma_6_0_1.bin", "fw/gc_11_0_1_mes_2.bin",
            "fw/gc_11_0_1_mes1.bin", "fw/gc_11_0_1_imu.bin", "fw/gc_11_0_1_rlc.bin")
RUNTIME = tuple(Path("/Library/GPUBundles") / relative for relative in (
    "NVMTLDriver.bundle/Contents/Info.plist", "NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver",
    "nvmtl/libvulkan.dylib", "nvmtl/libvulkan_radeon.dylib", "nvmtl/radeon_icd.json",
))
KEXTS = ("org.drip.PhxBringup", "com.luuumi.PhxAccel")
UNAVAILABLE = ("phx_cc6", "phx_wdt_state", "phx_ktext_on", "phx_ktext_hits",
               "phx_dma_unsafe", "phx_mem_quarantined", "phx_mem_quarantine_total",
               "phx_mem_reclaimed", "phx_vm_faults", "phx_tlb_timeouts")
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/empty", "LANG": "C", "LC_ALL": "C"}
CLOSED = b"# RX16 trial: built-in probes only\n"
WINDOWSERVER = CLOSED + b"!WindowServer\n"
READY_LIMIT = 8 * 60


class TrialError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise TrialError(message)


def secure(path, directory=False):
    path = Path(path)
    info = path.stat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    require(expected(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            f"insecure permissions or ownership: {path}")
    for parent in path.resolve().parents:
        info = parent.stat()
        require(info.st_uid == 0 and not info.st_mode & 0o022, f"insecure parent: {parent}")


def sync_dir(path):
    with directory_fd(path) as fd:
        os.fsync(fd)


@contextmanager
def directory_fd(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        yield fd
    finally:
        os.close(fd)


def atomic_write(path, value, mode=0o600, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            tmp.write(value)
            tmp.flush()
            os.fchmod(tmp.fileno(), mode)
            if owner is not None:
                os.fchown(tmp.fileno(), *owner)
            if sys.platform == "darwin":
                fcntl.fcntl(tmp.fileno(), fcntl.F_FULLFSYNC)
            else:
                os.fsync(tmp.fileno())
            os.replace(pending, path)
            sync_dir(path.parent)
        finally:
            if pending.exists():
                pending.unlink()


def write_json(path, value):
    atomic_write(path, (json.dumps(value, sort_keys=True) + "\n").encode())


def read_json(path):
    return json.loads(path.read_text())


def remove(path):
    if path.exists():
        path.unlink()
        sync_dir(path.parent)


def digest(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
        return sha.hexdigest()


def console_extent(events, boot):
    console, panel = set(), set()
    for event in events:
        if not isinstance(event, dict) or str(event.get("bootUUID")).upper() != boot:
            continue
        message = event.get("eventMessage", "")
        match = re.fullmatch(r"PhxFB: console: (\d+)x(\d+) row (\d+) depth 32 at physical (0x[0-9a-f]+)", message.strip())
        if match:
            width, height, row, address = match.groups()
            console.add((int(width), int(height), int(row), int(address, 16)))
        match = re.fullmatch(r"PhxFB: panel published: (\d+)x(\d+) row (\d+) at (0x[0-9a-f]+) \(vbl timer running\)", message.strip())
        if match:
            width, height, row, address = match.groups()
            panel.add((int(width), int(height), int(row), int(address, 16)))
    require(len(console) == 1 and console == panel, "missing or inconsistent current-boot panel geometry")
    width, height, row, address = console.pop()
    require(width > 0 and row >= width * 4, "invalid console stride")
    return address, row, height


class Host:
    def command(self, *args, check=True, timeout=15, env=None):
        result = subprocess.run(list(map(str, args)), env=ENV if env is None else env,
                                capture_output=True, text=True, timeout=timeout)
        if check and result.returncode:
            raise TrialError(f"{args[0]} {args[1:]} exited {result.returncode}: {result.stderr.strip()}")
        return result

    def boot(self):
        return str(uuid.UUID(self.command(SYSCTL, "-n", "kern.bootsessionuuid").stdout.strip())).upper()

    def counter(self, key):
        return int(self.command(SYSCTL, "-n", f"debug.{key}").stdout.strip())

    def setting(self, key, value):
        self.command(SYSCTL, "-w", f"debug.{key}={value}")

    def verify_metal_environment(self):
        result = self.command(LAUNCHCTL, "getenv", "NVMTL_ENABLE", check=False)
        require(result.returncode in (0, 1) and not result.stdout,
                "global NVMTL_ENABLE is set or cannot be checked")

    def nvram_absent(self):
        result = self.command(NVRAM, "phxfb-boot", check=False)
        return result.returncode != 0 and "data was not found" in result.stderr and "phxfb-boot" in result.stderr

    def isolated_nvram(self):
        # Deleting an already-absent variable may fail. The readback decides.
        self.command(NVRAM, "-d", "phxfb-boot", check=False)
        self.command(NVRAM, "IONVRAM-FORCESYNCNOW-PROPERTY=phxfb")
        require(self.nvram_absent(), "cannot confirm phxfb-boot is absent")

    def loaded(self, job):
        result = self.command(LAUNCHCTL, "print", "system/" + job, check=False)
        if result.returncode == 0:
            return True
        require(result.returncode == 113 and "Could not find service" in result.stderr,
                f"cannot confirm whether {job} is loaded")
        return False

    def disabled(self, job):
        output = self.command(LAUNCHCTL, "print-disabled", "system").stdout
        require("disabled services" in output, "cannot read launchd disabled state")
        match = re.search(r'"' + re.escape(job) + r'"\s*=>\s*(disabled|enabled|true|false)\b', output)
        require(match or f'"{job}"' not in output, f"unrecognized launchd state: {job}")
        return bool(match and match[1] in ("disabled", "true"))

    def set_disabled(self, job, disabled):
        self.command(LAUNCHCTL, "disable" if disabled else "enable", "system/" + job)
        require(self.disabled(job) == disabled, f"persistent state of {job} did not change")

    def unload(self, job):
        if self.loaded(job):
            self.command(LAUNCHCTL, "bootout", "system/" + job)
        deadline = self.now() + 10
        while self.loaded(job) and self.now() < deadline:
            self.sleep(0.2)
        require(not self.loaded(job), f"{job} is still loaded")

    def load(self, job):
        if not self.loaded(job):
            self.command(LAUNCHCTL, "bootstrap", "system", JOBS / (job + ".plist"))
        require(self.loaded(job), f"{job} did not load")

    def process_exists(self, match, name):
        result = self.command(PGREP, match, name, check=False)
        require(result.returncode in (0, 1), f"cannot check process: {name}")
        return result.returncode == 0

    def busy(self):
        return self.process_exists("-f", LEGACY_WRITERS) or self.process_exists("-x", "shutdown")

    def registry(self, name, depth=1):
        return self.command(IOREG, "-r", "-c", name, "-d", depth, "-l", "-w0").stdout

    def panel_held(self):
        panel = self.registry("PhxAMDFB", 2)
        return bool(panel and "IOFramebufferUserClient" not in panel and self.counter("phxfb_hold") == 1)

    def gpu_off(self):
        return (not self.registry("PhxAMDFB").strip() and not self.registry("NMXAccel").strip()
                and self.nvram_absent())

    def kexts(self, expected):
        output = self.command("/usr/bin/kmutil", "showloaded").stdout
        for name, ident in expected.items():
            matches = [line for line in output.splitlines() if re.search(r"\b" + re.escape(name) + r"\b", line)]
            require(len(matches) == 1 and ident.upper() in matches[0].upper(), f"loaded UUID mismatch: {name}")

    def log_entries(self, predicate, span="boot"):
        output = self.command("/usr/bin/log", "show", "--last", span, "--style", "ndjson",
                              "--no-pager", "--predicate", predicate).stdout
        return [json.loads(line) for line in output.splitlines() if line.strip()]

    def faults(self, boot, span="60s"):
        predicate = 'process == "kernel" AND eventMessage CONTAINS "TLB invalidation failed; retaining GPU resources"'
        return any(isinstance(row, dict) and str(row.get("bootUUID")).upper() == boot
                   for row in self.log_entries(predicate, span))

    def reports(self):
        return {path.name for path in REPORTS.iterdir() if path.name.startswith(("WindowServer-", "WindowServer_"))}

    def windowserver(self):
        result = self.command(PGREP, "-x", "WindowServer", check=False)
        return result.stdout.strip() if result.returncode == 0 else ""

    def timer_running(self):
        info = self.command(LAUNCHCTL, "print", "system/" + TIMER).stdout
        return re.search(r"^\s*pid = [1-9][0-9]*\s*$", info, re.M) is not None

    def timer_start(self):
        self.command(LAUNCHCTL, "kickstart", "system/" + TIMER)

    def reboot(self):
        self.command(SHUTDOWN, "-r", "now")

    def now(self):
        return time.monotonic()

    def sleep(self, seconds):
        time.sleep(seconds)

    @contextmanager
    def phase_watchdog(self):
        process = subprocess.Popen(
            ["/usr/bin/perl", "-e", "sleep shift; exec @ARGV or die $!;", "240", SHUTDOWN, "-r", "now"],
            start_new_session=True, env=ENV, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)


class Trial:
    def __init__(self, host):
        self.host = host
        self.boot = host.boot()

    @contextmanager
    def lock(self, name, wait=False):
        with (STATE / name).open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True

    def evidence(self, message):
        print(f"{self.boot} {message}", flush=True)

    def manifest(self):
        path = BASE / "manifest.json"
        secure(path)
        data = read_json(path)
        require(data["candidate_sha"] == CANDIDATE, "manifest candidate SHA does not match launcher")
        require(set(data["loaded_uuids"]) == set(KEXTS), "incomplete candidate kext identities")
        require(set(data["rollback_uuids"]) == set(KEXTS), "incomplete rollback kext identities")
        for group in ("loaded_uuids", "rollback_uuids"):
            for ident in data[group].values():
                uuid.UUID(ident)
        paths = {*map(str, RUNTIME), str(PYTHON), *(str(BASE / relative) for relative in REQUIRED),
                 *(str(JOBS / (job + ".plist")) for job in (BOOT, TIMER))}
        require(paths <= data["files"].keys(), "incomplete payload manifest")
        for filename, record in data["files"].items():
            path = Path(filename)
            require(path.is_absolute() and path.resolve(strict=True) == Path(record["target"]), f"unexpected resolved target: {path}")
            secure(path)
            require(digest(path) == record["sha256"], f"SHA-256 mismatch: {path}")
        backup = Path(data["verified_backup"]["path"])
        require(backup.is_absolute(), "backup verification path must be absolute")
        secure(backup)
        require(digest(backup) == data["verified_backup"]["sha256"] and backup.stat().st_size,
                "verified backup inventory differs or is empty")
        for job in (BOOT, TIMER):
            path = JOBS / (job + ".plist")
            require(not path.is_symlink(), f"launchd plist is a symlink: {job}")
            with path.open("rb") as file:
                config = plistlib.load(file)
            action = "run" if job == BOOT else "timer"
            require(config["Label"] == job and config["RunAtLoad"] is (job == BOOT)
                    and config["KeepAlive"] is False
                    and config["ProgramArguments"] == [PYTHON, "-E", "-s", "-S", str(BASE / "trial.py"), action],
                    f"unexpected launchd plist configuration: {job}")
        return data

    def no_legacy_request(self):
        require(not any(path.exists() for path in OBSOLETE), "stale legacy boot request or guard arming")
        for marker in ("phxboot-off", "phxboot-daily-block"):
            require((DAILY / marker).is_file(), f"required legacy safety marker missing: {marker}")

    def legacy_clear(self):
        self.no_legacy_request()
        require(not self.host.busy(), "legacy launcher or shutdown is active")
        self.host.verify_metal_environment()

    def isolated(self):
        self.legacy_clear()
        require(all(self.host.disabled(job) and not self.host.loaded(job) for job in LEGACY),
                "daily boot jobs are not isolated")

    def install(self):
        require(self.host.gpu_off(), "installation requires a GPU-off boot")
        self.no_legacy_request()
        require(not self.host.process_exists("-x", "shutdown"), "shutdown is active")
        self.manifest()
        snapshot_path = STATE / "rollback.json"
        if not snapshot_path.exists():
            secure(ALLOW.parent, directory=True)
            allow = None
            if ALLOW.exists():
                require(not ALLOW.is_symlink(), "allow-list must be a regular file")
                secure(ALLOW)
                info = ALLOW.stat()
                allow = {"content": base64.b64encode(ALLOW.read_bytes()).decode(),
                         "uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode)}
            jobs = {}
            for job in LEGACY:
                plist = JOBS / (job + ".plist")
                loaded, disabled = self.host.loaded(job), self.host.disabled(job)
                require(not loaded or plist.is_file(), f"missing configuration of loaded {job}")
                jobs[job] = {"disabled": disabled, "loaded": loaded,
                             "plist_sha256": digest(plist) if plist.is_file() else None}
            write_json(snapshot_path, {"boot": self.boot, "jobs": jobs, "allow": allow})
        require(not (STATE / "deactivated").exists(), "complete rollback before reinstalling")
        for job in LEGACY:
            self.host.set_disabled(job, True)
            self.host.unload(job)
        self.isolated()
        atomic_write(ALLOW, CLOSED, 0o644)
        for job in (TIMER, BOOT):
            self.host.set_disabled(job, False)
            self.host.load(job)
        self.evidence("isolation installed; perform an unarmed GPU-off verification boot")

    def verify_off(self):
        snapshot = read_json(STATE / "rollback.json")
        require(self.boot != snapshot["boot"], "verify on the next GPU-off boot")
        self.isolated()
        require(self.host.gpu_off() and not (STATE / "request.json").exists(), "unarmed GPU-off verification failed")
        require(all(self.host.loaded(job) and not self.host.disabled(job) for job in (BOOT, TIMER)),
                "trial services are missing or disabled")
        require(not (STATE / "deactivated").exists(), "trial is deactivated")
        self.host.kexts(self.manifest()["loaded_uuids"])
        write_json(STATE / "verified.json", {"boot": self.boot, "manifest": digest(BASE / "manifest.json")})
        self.evidence("unarmed GPU-off boot verified")

    def arm(self, limit):
        require(limit >= READY_LIMIT, "time limit must allow for startup")
        verified = read_json(STATE / "verified.json")
        require(verified["boot"] == self.boot, "GPU-off verification is not from this boot")
        require(not (STATE / "attempt.json").exists() and not (STATE / "request.json").exists(),
                "this installation already has a request or attempt")
        require(not (STATE / "deactivated").exists(), "trial is deactivated")
        self.isolated()
        require(self.host.gpu_off() and self.host.loaded(BOOT) and self.host.loaded(TIMER),
                "arming requires a verified unarmed GPU-off boot")
        self.manifest()
        require(verified["manifest"] == digest(BASE / "manifest.json"), "manifest changed since GPU-off verification")
        write_json(STATE / "request.json", {"prepared_in": self.boot, "limit": limit, "manifest": verified["manifest"]})
        self.host.command(NVRAM, "phxfb-boot=1")
        self.host.command(NVRAM, "IONVRAM-FORCESYNCNOW-PROPERTY=phxfb")
        output = self.host.command(NVRAM, "phxfb-boot").stdout.strip()
        require(output.split() == ["phxfb-boot", "1"], "arming readback failed; do not retry or reboot")
        self.evidence("one trial request persisted; restart is a separate operator action")

    def consume(self):
        request = STATE / "request.json"
        attempt = STATE / "attempt.json"
        if not request.exists() or attempt.exists():
            return None
        ticket = read_json(request)
        if ticket["prepared_in"] == self.boot:
            return None
        # Rename and sync before any GPU client call. attempt.json is never reused.
        os.replace(request, attempt)
        sync_dir(STATE)
        os.sync()
        return ticket

    def proof(self):
        manifest = self.manifest()
        self.host.kexts(manifest["loaded_uuids"])
        self.host.command("/usr/bin/perl", "-e", "exit 0")
        report = self.host.registry("PhxBringup")
        keys = ("phx-build", "phx-fb-mc-base", "phx-fb-phys", "phx-fb-size", "phx-fb-aper-phys", "phx-fb-aper-len")
        fields = []
        for key in keys:
            matches = re.findall(r'^\s*"' + key + r'"\s*=\s*(\d+)\s*$', report, re.M)
            require(len(matches) == 1, f"missing or ambiguous registry property: {key}")
            fields.append(int(matches[0]))
        build, mc, phys, size, bar, aperture = fields
        require(build == 34, "candidate is not PhxBringup build 34")
        predicate = 'process == "kernel" AND (eventMessage BEGINSWITH "PhxFB: console:" OR eventMessage BEGINSWITH "PhxFB: panel published:")'
        geometry = console_extent(self.host.log_entries(predicate), self.boot)
        report = self.mesboot("layout").stdout
        self.evidence(report.strip())
        start, end = check_layout(report, (mc, phys, size), bar, aperture, *geometry)
        self.evidence(f"BAR={bar:#x} stride={geometry[1]} height={geometry[2]} scan-out=[{start:#x}, {end:#x})")
        require(self.host.counter("phx_hang_ms") == 3000 and self.host.counter("phx_hang_kills") == 0,
                "b34 hang counters missing or unsafe")
        for key in UNAVAILABLE:
            self.evidence(f"debug.{key}: unsupported on b34")

    def mesboot(self, stage, env=None):
        return self.host.command(BASE / "phxctl/mesboot", stage, env=env)

    def gate(self):
        require(not (STATE / "stop.json").exists() and self.host.timer_running(), "trial timer stopped or requested stop")
        require(self.host.panel_held(), "panel hold expired or WindowServer opened early")
        self.isolated()

    def compute(self):
        self.gate()
        self.host.command("/bin/bash", BASE / "bringup5.sh", timeout=None)
        with self.host.phase_watchdog():
            self.gate()
            for register, value in (("0xDE0", "1"), ("0xA802", "0"), ("0xA803", "0x01000000")):
                self.host.command(BASE / "phxctl/phxctl", "wreg", register, value)
            self.gate()
            gart = self.mesboot("gart").stdout
            match = re.search(r"^gart: ack17=0x([0-9a-f]+) ctx0=", gart, re.M)
            require(match and int(match[1], 16) != 0xFFFFFFFF and int(match[1], 16) & 1,
                    "GART invalidation did not return a valid ACK")
            self.evidence(gart.strip())
            self.gate()
            self.mesboot("mes")
            self.gate()
            result = self.mesboot("kiqsched", dict(ENV, MESBOOT_MC="1", MESBOOT_CS="1", ADOPT="1",
                                                 MESBOOT_GFX="1", ADOPT_GFX="1")).stdout.splitlines()
            require("adopt queue -> kr 0x0" in result and "adopt gfx queue -> kr 0x0" in result,
                    "compute or graphics adoption not verified")
            self.gate()
        require(not self.host.faults(self.boot, "boot"), "GPU TLB invalidation failed during bring-up")
        self.mesboot("claim")

    def arm_panel(self):
        self.gate()
        deadline = self.host.now() + 20
        while not self.host.registry("NMXAccel").strip() and self.host.now() < deadline:
            self.host.sleep(1)
            self.gate()
        require(self.host.registry("NMXAccel").strip(), "NMXAccel did not attach")
        self.host.setting("phxbos_flush", 0)
        for key, value in (("nvaccelfb", 1), ("nvaccel_iop", 1), ("nvaccelfb", 3), ("phxagdc", 1),
                           ("nvaccel_iop_sse", 1), ("nvaccel_iop_vsync", 1)):
            self.gate()
            self.host.setting(key, value)
            if key == "nvaccelfb":
                self.host.sleep(1)
        with self.lock("reboot.lock") as acquired:
            require(acquired, "GPU-off return is already in progress")
            self.gate()
            atomic_write(ALLOW, WINDOWSERVER, 0o644)
            self.host.setting("phxfb_hold", 0)

    def monitor(self, reports, start, limit):
        ready_at = None
        last_frame = self.host.counter("nvaccel_iop_ok")
        last_progress = self.host.now()
        windowserver = ""
        while self.host.now() < start + limit:
            if (STATE / "stop.json").exists():
                return
            require(ready_at is not None or self.host.now() < start + READY_LIMIT, "accelerated session was not ready within eight minutes")
            require(self.host.timer_running(), "independent timer exited")
            require(self.host.counter("phx_hang_kills") == 0, "GPU hang recovery counter increased")
            require(not self.host.faults(self.boot), "GPU TLB invalidation failed")
            require(self.host.registry("PhxAMDFB").strip(), "panel lost")
            require(not (self.host.reports() - reports), "new WindowServer crash or hang report")
            old_pid, pid = windowserver, self.host.windowserver()
            require(not old_pid or pid == old_pid, "WindowServer exited or restarted")
            frame = self.host.counter("nvaccel_iop_ok")
            require(frame >= last_frame, "panel frame counter reset")
            if pid and frame > last_frame:
                windowserver = pid
                last_progress = self.host.now()
                if ready_at is None:
                    ready_at = last_progress
                    write_json(STATE / "session-ready.json", {"boot": self.boot, "since": ready_at})
                    self.evidence(f"accelerated WindowServer={pid}, panel frames={frame}, monotonic={ready_at:.3f}")
            require(ready_at is None or self.host.now() - last_progress < 90, "panel frames stopped progressing")
            last_frame = frame
            self.host.sleep(5)
        if ready_at is not None:
            self.evidence(f"observed accelerated session seconds={self.host.now() - ready_at:.1f}")

    def wait_for_panel(self, deadline):
        while self.host.now() < deadline:
            if self.host.panel_held() and self.host.nvram_absent():
                return
            self.host.sleep(1)
        raise TrialError("held candidate panel or kernel NVRAM consumption could not be verified")

    def run(self):
        if not (STATE / "rollback.json").exists() or (STATE / "deactivated").exists():
            return
        ticket = self.consume()
        if ticket is None:
            if self.host.gpu_off():
                self.isolated()
                atomic_write(ALLOW, CLOSED, 0o644)
                self.evidence("GPU-off boot; no runnable request")
            elif (STATE / "attempt.json").exists():
                self.evidence("request already consumed; GPU-off state could not be verified")
            return
        try:
            atomic_write(ALLOW, CLOSED, 0o644)
            reports = self.host.reports()
            self.isolated()
            start = self.host.now()
            try:
                self.wait_for_panel(start + 60)
            finally:
                # Give the kernel its chance to use the arming before clearing it.
                self.host.isolated_nvram()
            require(type(ticket["limit"]) is int and ticket["limit"] >= READY_LIMIT, "invalid time limit")
            write_json(STATE / "timer.json", {"boot": self.boot, "start": start, "limit": ticket["limit"]})
            self.host.timer_start()
            live = STATE / "timer-live.json"
            timer_deadline = self.host.now() + 10
            while not live.exists() and self.host.now() < timer_deadline:
                self.host.sleep(0.2)
            require(live.exists() and read_json(live) == {"boot": self.boot}, "independent timer not ready")
            self.gate()
            require(ticket["manifest"] == digest(BASE / "manifest.json"), "manifest changed after arming")
            self.proof()
            self.compute()
            self.arm_panel()
            self.monitor(reports, start, ticket["limit"])
            if not (STATE / "stop.json").exists():
                self.stop("trial time limit")
        except (ValueError, KeyError, OSError, subprocess.SubprocessError, TrialError) as exc:
            self.stop(str(exc))
            raise

    def record_stop(self, reason):
        path = STATE / "stop.json"
        if not path.exists():
            write_json(path, {"boot": self.boot, "reason": reason})

    def close_allow_on_return(self):
        try:
            atomic_write(ALLOW, CLOSED, 0o644)
        except OSError as error:
            self.evidence(f"could not close Metal allow-list on return: {error}")

    def stop(self, reason):
        self.evidence(reason)
        with self.lock("reboot.lock", wait=True):
            self.record_stop(reason)
            self.close_allow_on_return()
        # If the timer failed to start or exited, claim the return here.
        # The same lock and marker prevent a second restart request.
        try:
            if (STATE / "timer-live.json").exists() and self.host.timer_running():
                return
        except (TrialError, OSError, subprocess.SubprocessError) as error:
            self.evidence(f"could not verify return timer: {error}")
        try:
            if self.host.gpu_off():
                return
        except (TrialError, OSError, subprocess.SubprocessError) as error:
            self.evidence(f"could not verify current GPU state: {error}")
        self.reboot_once()

    def reboot_once(self):
        with self.lock("reboot.lock", wait=True):
            marker = STATE / "reboot.json"
            if marker.exists():
                return
            try:
                self.isolated()
            except (TrialError, OSError, subprocess.SubprocessError) as error:
                self.evidence(f"isolation changed on return: {error}")
            self.close_allow_on_return()
            self.host.isolated_nvram()
            self.record_stop("controlled GPU-off return")
            write_json(marker, {"boot": self.boot})
            self.host.reboot()

    def timer(self):
        ticket = STATE / "timer.json"
        if not ticket.exists():
            return
        state = read_json(ticket)
        if state["boot"] != self.boot or not (STATE / "attempt.json").exists():
            return
        write_json(STATE / "timer-live.json", {"boot": self.boot})
        while True:
            stop = STATE / "stop.json"
            elapsed = self.host.now() - state["start"]
            if stop.exists() or elapsed >= state["limit"] or (elapsed >= READY_LIMIT and not self.ready_in_time(state)):
                self.evidence(f"independent timer returning to GPU-off after {elapsed:.1f}s")
                self.reboot_once()
                return
            self.host.sleep(1)

    def ready_in_time(self, state):
        ready = STATE / "session-ready.json"
        if not ready.exists():
            return False
        record = read_json(ready)
        return record["boot"] == self.boot and state["start"] <= record["since"] < state["start"] + READY_LIMIT

    def deactivate(self):
        require(self.host.gpu_off(), "deactivation requires a GPU-off boot and absent NVRAM arming")
        write_json(STATE / "deactivated", {"boot": self.boot})
        for job in (BOOT, TIMER):
            self.host.set_disabled(job, True)
            self.host.unload(job)
        remove(STATE / "request.json")

    def restore(self):
        require(self.host.gpu_off(), "restore requires GPU-off boot and absent NVRAM arming")
        self.deactivate()
        snapshot = read_json(STATE / "rollback.json")
        secure(BASE / "manifest.json")
        data = read_json(BASE / "manifest.json")
        self.host.kexts(data["rollback_uuids"])
        require(not any(path.exists() for path in OBSOLETE), "legacy request or guard arming present")
        for job, saved in snapshot["jobs"].items():
            plist = JOBS / (job + ".plist")
            actual = digest(plist) if plist.is_file() else None
            require(actual == saved["plist_sha256"], f"rollback plist differs: {job}")
        allow = snapshot["allow"]
        if allow is None:
            remove(ALLOW)
        else:
            atomic_write(ALLOW, base64.b64decode(allow["content"]), allow["mode"], (allow["uid"], allow["gid"]))
        for job, saved in snapshot["jobs"].items():
            if saved["loaded"] and not self.host.loaded(job):
                self.host.set_disabled(job, False)
                self.host.load(job)
            if not saved["loaded"]:
                self.host.unload(job)
            self.host.set_disabled(job, saved["disabled"])
            require(self.host.loaded(job) == saved["loaded"], f"wrong restored load state: {job}")
        require(self.host.nvram_absent(), "NVRAM changed during restore")
        self.evidence("saved GPU-off launchd and Metal state restored")


def main():
    os.umask(0o077)
    require(os.geteuid() == 0, "root required")
    action = sys.argv[1]
    if action == "install":
        STATE.mkdir(mode=0o700, exist_ok=True)
    secure(BASE, directory=True)
    secure(STATE, directory=True)
    trial = Trial(Host())
    with trial.lock("timer.lock" if action == "timer" else "launch.lock") as acquired:
        if not acquired:
            return
        if action == "arm" and len(sys.argv) == 3:
            trial.arm(int(sys.argv[2]))
        elif action in ("install", "verify-off", "run", "timer", "deactivate", "restore") and len(sys.argv) == 2:
            getattr(trial, action.replace("-", "_"))()
        else:
            raise TrialError("expected install, verify-off, arm SECONDS, run, timer, deactivate, or restore")


if __name__ == "__main__":
    try:
        main()
    except (TrialError, OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as error:
        sys.exit(f"RX16 trial: {error}")
