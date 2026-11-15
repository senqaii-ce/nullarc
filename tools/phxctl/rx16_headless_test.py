#!/usr/bin/env python3
"""One-shot, logged RX16 headless bring-up. Default is read-only preflight.

Uses installed build 60 and firmware with the layout-aware mesboot. Never arms
the display, changes NVRAM, removes phxboot-off, or schedules a reboot. A failed
run must be inspected and the machine rebooted before another bring-up attempt.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time

GPU = Path('/Users/Shared/gpu')
PHX = GPU / 'phxctl/phxctl'
ALLOW = Path('/Library/GPUBundles/nvmtl-allow.txt')
ATTEMPT = Path('/var/db/rx16-headless-test-attempt.json')
# Preserve the installed firmware order and placement; derive address words below.
FIRMWARE = [
    ('gc_11_0_1_pfp.bin', 256, 263168, 2, 0x000000),
    ('gc_11_0_1_me.bin', 256, 263168, 1, 0x100000),
    ('gc_11_0_1_mec.bin', 256, 267008, 4, 0x200000),
    ('sdma_6_0_1.bin', 256, 17408, 71, 0x380000),
    ('sdma_6_0_1.bin', 17664, 16896, 72, 0x3C0000),
    ('gc_11_0_1_mes_2.bin', 256, 135648, 33, 0x400000),
    ('gc_11_0_1_mes_2.bin', 135904, 131072, 34, 0x440000),
    ('gc_11_0_1_mes1.bin', 256, 104272, 81, 0x480000),
    ('gc_11_0_1_mes1.bin', 104528, 131072, 82, 0x4C0000),
    ('gc_11_0_1_imu.bin', 256, 66048, 68, 0x500000),
    ('gc_11_0_1_imu.bin', 66304, 66048, 69, 0x600000),
    ('gc_11_0_1_rlc.bin', 25344, 2560, 20, 0x700000),
    ('gc_11_0_1_rlc.bin', 27904, 21104, 21, 0x720000),
    ('gc_11_0_1_rlc.bin', 49008, 66048, 26, 0x800000),
    ('gc_11_0_1_rlc.bin', 115056, 33280, 48, 0x840000),
    ('gc_11_0_1_rlc.bin', 148336, 8704, 25, 0x880000),
    ('gc_11_0_1_rlc.bin', 256, 25088, 8, 0x300000),
]

def read(*args):
    return subprocess.check_output([str(a) for a in args], timeout=15)

def service(name):
    return read('/usr/sbin/ioreg', '-rc', name, '-d0').strip()

def preflight(mesboot):
    if os.geteuid() != 0:
        raise RuntimeError('run with sudo; even read-only driver access requires root')
    if not (GPU / 'phxboot-off').is_file():
        raise RuntimeError('startup kill switch must remain present')
    if service('PhxAMDFB') or service('NMXAccel'):
        raise RuntimeError('display or accelerator is already active; refusing reinitialization')
    if b'AC Power' not in read('/usr/bin/pmset', '-g', 'batt'):
        raise RuntimeError('connect AC power')
    nv = subprocess.run(['/usr/sbin/nvram', 'phxfb-boot'], capture_output=True, timeout=10)
    if nv.returncode != 1 or b'data was not found' not in nv.stderr:
        raise RuntimeError('phxfb-boot must be absent')
    # This read-only diagnostic connection also publishes the driver's lazy BSD counters.
    output = read(mesboot, 'layout').decode()
    if 'physical=0x340000000 size=0x100000000 GART-root=0x342400000' not in output:
        raise RuntimeError('mesboot layout disagrees with live registry')
    values = {}
    for key, expected in [('phx_cc6', 0), ('phx_wdt_state', 1), ('phx_ktext_on', 1), ('phx_ktext_hits', 0),
                          ('phx_mem_bytes', 0), ('phx_vm_faults', 0), ('phxbos_flush', 0),
                          ('phx_dma_unsafe', 0), ('phx_tlb_timeouts', 0), ('phx_mem_quarantined', 0),
                          ('phx_mem_quarantine_total', 0), ('phx_mem_reclaimed', 0)]:
        values[key] = int(read('/usr/sbin/sysctl', '-n', 'debug.' + key))
        if values[key] != expected:
            raise RuntimeError(f'unexpected {key}: {values[key]}')
    entries = plistlib.loads(read('/usr/sbin/ioreg', '-arc', 'PhxBringup', '-d1'))
    p = entries[0]
    layout = {k: p[k] for k in ('phx-build', 'phx-fb-mc-base', 'phx-fb-phys', 'phx-fb-size')}
    if p.get('phx-tlb-timeout-us') != 100000:
        raise RuntimeError('expected b60 100 ms GPUVM acknowledgement policy')
    if layout != {'phx-build': 60, 'phx-fb-mc-base': 0x8000000000,
                  'phx-fb-phys': 0x340000000, 'phx-fb-size': 0x100000000}:
        raise RuntimeError(f'this experiment is scoped to the inspected RX16: {layout}')
    # NMXAccel's display counters do not exist until claim starts the service.
    # Its absence and PhxAMDFB's absence were checked above; verify headless publication after claim.
    fw_hashes = {}
    for name, off, size, *_ in FIRMWARE + [('psp_13_0_4_toc.bin', 256, 2304, 0, 0)]:
        path = GPU / 'fw' / name
        if path.stat().st_size < off + size:
            raise RuntimeError(f'truncated firmware: {name}')
        fw_hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    mc, pa = layout['phx-fb-mc-base'], layout['phx-fb-phys']
    words = lambda value: [hex(value & 0xffffffff), hex(value >> 32)]
    toc = ['raw', '0x20', *words(mc+0x4000000), '0x900', '0', '0', '0']
    tmr = ['raw', '0x5', *words(mc+0x8000000), '0x4000000', '0x2', *words(pa+0x8000000)]
    return {'layout': layout, 'guards': values, 'firmware_sha256': fw_hashes,
            'boot': read('/usr/sbin/sysctl', '-n', 'kern.boottime').decode().strip(),
            'toc': toc, 'tmr': tmr, 'mesboot': output.strip()}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--mesboot', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--run', action='store_true', help='perform the single live bring-up after preflight')
    args = ap.parse_args()
    state = preflight(args.mesboot.resolve())
    print(json.dumps(state, indent=2), flush=True)
    if not args.run:
        return
    if ATTEMPT.exists() and json.loads(ATTEMPT.read_text()).get('boot') == state['boot']:
        raise RuntimeError('a bring-up was already attempted in this boot; inspect it and reboot before retrying')
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'preflight.json').write_text(json.dumps(state, indent=2) + '\n')
    backups = args.output / 'before'
    backups.mkdir()
    for path in [ALLOW, GPU/'bringup5.sh', GPU/'full.sh', GPU/'phxboot.sh', PHX, GPU/'phxctl/mesboot']:
        shutil.copy2(path, backups / path.name)
    (backups/'sha256.json').write_text(json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                                 for p in backups.iterdir()}, indent=2))
    log = (args.output/'bringup.log').open('x', buffering=1)
    def record(text):
        line = f'{datetime.datetime.now().astimezone().isoformat()} {text}'
        print(line, flush=True)
        print(line, file=log, flush=True)
        os.fsync(log.fileno())
    def run(exe, *cmd, env=None):
        record('START ' + ' '.join(map(str, [exe, *cmd])))
        result = subprocess.run([str(exe), *map(str, cmd)], capture_output=True, text=True,
                                timeout=30, env=env)
        out = result.stdout + result.stderr
        record(out.rstrip())
        if result.returncode or re.search(r'\b(?:err|error|TIMEOUT|failed)\b', out, re.I):
            raise RuntimeError(f'command failed: {cmd}')
        if any(int(x, 16) != 0 for x in re.findall(r'\b(?:kr|status)\s+(0x[0-9a-fA-F]+)', out)):
            raise RuntimeError(f'driver/PSP failure: {cmd}')
        if cmd and cmd[0] == 'smu' and 'resp 0x01 (OK)' not in out:
            raise RuntimeError(f'SMU rejected command: {cmd}')
        return out
    try:
        with ATTEMPT.open('w') as marker:
            json.dump({'boot': state['boot'], 'output': str(args.output.resolve())}, marker)
            marker.flush()
            os.fsync(marker.fileno())
        record('BEGIN headless validation: installed b60, unlocked submission waits, tests only')
        # Atomic, root-owned replacement; backup above is the exact previous list.
        temp = ALLOW.with_name(ALLOW.name + '.rx16-test-new')
        with temp.open('x') as f:
            f.write('# RX16 Test B: built-in test programs only; startup remains disabled\n-WindowServer\n')
        temp.chmod(0o644)
        temp.replace(ALLOW)
        run(PHX, 'psp', 'destroy')
        run(PHX, 'psp', 'create', '0x1100000')
        run(PHX, 'stage', GPU/'fw/psp_13_0_4_toc.bin', 256, 2304, '0x0')
        run(PHX, *state['toc'])
        run(PHX, *state['tmr'])
        for name, off, size, kind, buf in FIRMWARE:
            run(PHX, 'loadfw', GPU/'fw'/name, off, size, kind, hex(buf))
        run(PHX, 'autoload')
        for msg, param in [('0x3', 0), ('0x2', 0), ('0x16', 1)]:
            run(PHX, 'smu', msg, param)
        time.sleep(2)
        for reg, value in [('0xDE0', 1), ('0xA802', 0), ('0xA803', '0x01000000')]:
            run(PHX, 'wreg', reg, value)
        # Do not inherit experimental PTE/VM/display options from the invoking shell.
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'MESBOOT_MC': '1', 'MESBOOT_CS': '1',
               'ADOPT': '1', 'MESBOOT_GFX': '1', 'ADOPT_GFX': '1',
               'MESBOOT_GRBMLOG': str(args.output/'grbm.log')}
        for step in ('gart', 'mes', 'kiqsched', 'claim'):
            run(args.mesboot.resolve(), step, env=env)
        for _ in range(75):  # driver's headless publication timer is 60 s
            headless = subprocess.run(['/usr/sbin/sysctl', '-n', 'debug.nmxaccel_headless'],
                                      capture_output=True, text=True, timeout=10)
            if service('NMXAccel') and headless.returncode == 0 and headless.stdout.strip() == '1':
                break
            time.sleep(1)
        if not service('NMXAccel') or service('PhxAMDFB'):
            raise RuntimeError('headless accelerator did not publish, or display unexpectedly active')
        for key, expected in [('nmxaccel_headless', 1), ('nvaccelfb', 0), ('nvaccel_iop', 0),
                              ('phx_dma_unsafe', 0), ('phx_tlb_timeouts', 0), ('phx_mem_quarantined', 0)]:
            value = int(read('/usr/sbin/sysctl', '-n', 'debug.' + key))
            if value != expected:
                raise RuntimeError(f'unsafe post-claim state {key}={value}')
        record('BRINGUP_COMPLETE; wait for headless publication before running Metal tests')
    except BaseException as exc:
        record(f'STOPPED: {exc}; no automatic retry; startup kill switch remains set')
        raise

if __name__ == '__main__':
    main()
