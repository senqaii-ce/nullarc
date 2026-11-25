#!/usr/bin/env python3
"""RX16 recorder v9: independent heartbeat, cached counters, durable boot evidence.

Never polls MMIO or phx_cppc_dump. The only writes to the driver preserve the
existing opt-in C6/watchdog policy. Missing counters are null, never zero.
"""
import re
import ctypes
import ctypes.util
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

VERSION = 9
LOGDIR = Path('/var/log')
EVIDENCE = Path('/var/db/rx16-evidence')
KEYS = '''phx_pm_gfxclk phx_pm_busy phx_pm_socket_mw phx_pm_apu_mw
phx_pm_core_mw_avg phx_pm_gfx_temp phx_pm_soc_temp phx_pm_throttler
phx_pm_errors phx_pm_cg_state phx_mem_bytes phx_mem_deferred phx_mem_close_busy
phx_hang_kills phx_mem_ref_alloc phx_mem_ref_cap phx_cc6 phx_wdt_enable
phx_wdt_state phx_ktext_on phx_ktext_hits phx_vm_faults phx_dma_unsafe
phx_tlb_timeouts phx_tlb_slow_acks phx_tlb_max_us phx_mem_quarantined
phx_mem_quarantine_total phx_mem_reclaimed nmxaccel_headless nvaccelfb nvaccel_iop
phxbos_flush phx_gpu_state phx_gpu_freezes phx_gpu_resumes phx_submit_waits phx_submit_busy
phx_reclaim_probe_hits nvaccel_iop_ok phxfb_vbl_n phxfb_vbl_late_us_max phxfb_vbl_late_us_sum
nvaccel_surface_gpu_wait_max_us phxfb_alias nvaccel_iop_sse nvaccel_iop_vsync phxagdc phx_pm_ms phx_pm_mode
phx_pm_gfx_max phx_vm_fault_mode phx_vm_fault_setup_fails phx_vm_fault_regs_lost
phx_vm_fault_refused phx_late_checked_pages phx_late_skipped_pages phx_late_hits
phx_late_held_bytes'''.split()
STRINGS = ['phx_ktext_last', 'phx_vm_last_fault', 'phx_wdt_info', 'phx_late_last']
libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
libc.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
libc.sysctlbyname.restype = ctypes.c_int
libc.mach_absolute_time.restype = ctypes.c_uint64
class Timebase(ctypes.Structure):
    _fields_ = [('numer', ctypes.c_uint32), ('denom', ctypes.c_uint32)]
_timebase = Timebase()
if libc.mach_timebase_info(ctypes.byref(_timebase)) or not _timebase.denom:
    raise RuntimeError('mach timebase unavailable')

def uptime_ns():
    return libc.mach_absolute_time() * _timebase.numer // _timebase.denom

def sysctl_bytes(name):
    n = ctypes.c_size_t()
    if libc.sysctlbyname(name.encode(), None, ctypes.byref(n), None, 0):
        return None
    if not 0 < n.value <= 2 * 1024 * 1024:
        return None
    buf = ctypes.create_string_buffer(n.value)
    if libc.sysctlbyname(name.encode(), buf, ctypes.byref(n), None, 0):
        return None
    return buf.raw[:n.value]

def text_value(name):
    data = sysctl_bytes(name)
    return None if data is None else data.rstrip(b'\0').decode('utf-8', 'replace')

def counter(name):
    data = sysctl_bytes('debug.' + name)
    return int.from_bytes(data, 'little', signed=True) if data is not None and len(data) in (4, 8) else None

def set_counter(name, value):
    v = ctypes.c_int(value)
    if libc.sysctlbyname(('debug.' + name).encode(), None, None, ctypes.byref(v), 4):
        raise OSError(ctypes.get_errno(), 'sysctl ' + name)

def sync_fd(fd):
    try:
        fcntl.fcntl(fd, 51)  # F_FULLFSYNC, including the device's volatile cache
    except OSError as exc:
        os.fsync(fd)
        print('F_FULLFSYNC failed; fsync used: ' + repr(exc), file=sys.stderr, flush=True)

def atomic_evidence(path, data):
    temp = path.with_suffix(path.suffix + '.new')
    with temp.open('wb') as out:
        out.write(data)
        out.flush()
        sync_fd(out.fileno())
    os.replace(temp, path)
    fd = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def ioreg_number(cls, key):
    """A numeric property of the first registry entry of a class, or None (B-71: phx-fb-phys of PhxBringup)."""
    try:
        out = subprocess.run(['/usr/sbin/ioreg', '-r', '-c', cls, '-d', '1', '-w', '0', '-k', key], capture_output=True,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'"%s" = (\d+)' % re.escape(key), out)
    return int(match.group(1)) if match else None

def flight_header(text):
    """B-71: whether the previous boot's flight header was valid where this boot read it, from phx_flight_prev."""
    if text is None:
        return {'flight_header_valid': None}
    first = text.splitlines()[0] if text else ''
    if first.startswith('boot #'):
        return {'flight_header_valid': True}
    match = re.search(r'magic (0x[0-9a-fA-F]+)', first)
    return {'flight_header_valid': False, 'flight_magic': match.group(1) if match else None}

def save_previous(boot, root=EVIDENCE):
    """A daemon restart is not another crash; preserve one record per current boot."""
    directory = root / boot
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    values = {name: text_value('debug.' + name) for name in ('phx_last_reset', 'phx_flight_prev')}
    ready = all(value is not None for value in values.values())
    path = directory / 'previous.json'
    if ready and not path.exists():
        # B-71 (orch-113): the carve-out address this boot read the record from, and whether the header there was valid
        extra = {'fb_phys': ioreg_number('PhxBringup', 'phx-fb-phys'), **flight_header(values['phx_flight_prev'])}
        atomic_evidence(path, (json.dumps({'observed_in_boot': boot, **values, **extra}, indent=2) + '\n').encode())
    raw_path = directory / 'flight-prev.bin'
    if not raw_path.exists():
        raw = sysctl_bytes('debug.phx_flight_prev_raw')
        if raw:
            atomic_evidence(raw_path, raw)
            atomic_evidence(directory / 'flight-prev.sha256', (hashlib.sha256(raw).hexdigest() + '\n').encode())
    return ready

class Recorder:
    def __init__(self, boot):
        self.boot = boot
        self.last = {}

    def write(self, stream, kind, **data):
        record = {'schema': VERSION, 'kind': kind, 'boot_id': self.boot, 'pid': os.getpid(),
                  'time': datetime.datetime.now().astimezone().isoformat(),
                  'monotonic_ns': time.monotonic_ns(), 'uptime_ns': uptime_ns(), **data}
        path = LOGDIR / ('rx16_' + stream + '.jsonl')
        # Each stream has exactly one writer. Preserve existing legacy text logs.
        if path.exists() and path.stat().st_size > 50 * 1024 * 1024:
            os.replace(path, path.with_suffix('.jsonl.1'))
        with path.open('ab') as out:
            out.write((json.dumps(record, separators=(',', ':')) + '\n').encode())
            out.flush()
            sync_fd(out.fileno())
        self.last[stream] = time.monotonic_ns()

    def loop(self, name, interval, work):
        while True:
            start = time.monotonic()
            try:
                work()
            except Exception as exc:
                print(f'{datetime.datetime.now().isoformat()} {name}: {exc!r}', file=sys.stderr, flush=True)
            time.sleep(max(0.05, interval - (time.monotonic() - start)))

    def heartbeat(self):
        # No driver access, subprocesses, IORegistry, or dependency on telemetry.
        self.write('heartbeat', 'heartbeat', workers=dict(self.last))

    def telemetry(self):
        self.write('telemetry', 'sample', values={k: counter(k) for k in KEYS},
                   details={k: text_value('debug.' + k) for k in STRINGS})

    def environment(self):
        def run(*args):
            p = subprocess.run(args, capture_output=True, text=True, timeout=5)
            return {'rc': p.returncode, 'out': p.stdout, 'err': p.stderr}
        self.write('environment', 'configuration',
                   driver=run('/usr/sbin/ioreg', '-rc', 'PhxBringup', '-d1'),
                   power=run('/usr/bin/pmset', '-g', 'batt'),
                   processes=run('/bin/ps', '-Ao', 'pid=,pcpu=,comm=', '-r')['out'].splitlines()[:8],
                   startup_disabled=Path('/Users/Shared/gpu/phxboot-off').exists(),
                   allow=Path('/Library/GPUBundles/nvmtl-allow.txt').read_text())

def main():
    boot = text_value('kern.bootsessionuuid')
    if not boot or any(c not in '0123456789ABCDEFabcdef-' for c in boot):
        raise RuntimeError('cannot establish boot session identity')
    recorder = Recorder(boot)
    def terminate(sig, frame):
        try:
            set_counter('phx_alive', 0)
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    configured = set()
    def alive():
        # Keep disk/IORegistry out of the watchdog feed path.
        for name, flag, value in [('phx_cc6', 'rx16-noc6', 0), ('phx_wdt_enable', 'rx16-wdt', 1)]:
            if name not in configured and Path('/usr/local/etc', flag).exists():
                set_counter(name, value)
                configured.add(name)
        set_counter('phx_alive', 1)
        recorder.last['watchdog'] = time.monotonic_ns()
    def previous():
        save_previous(boot)
    for name, interval, work in [('watchdog', 1, alive), ('telemetry', 1, recorder.telemetry),
                                 ('environment', 30, recorder.environment), ('previous', 30, previous)]:
        threading.Thread(target=recorder.loop, args=(name, interval, work), name=name, daemon=True).start()
    recorder.loop('heartbeat', 1, recorder.heartbeat)

if __name__ == '__main__':
    main()
