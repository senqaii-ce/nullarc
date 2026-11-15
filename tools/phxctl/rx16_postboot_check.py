#!/usr/bin/env python3
"""Read-only acceptance record after reboot; never initializes the GPU."""
import datetime
import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
import time

KEYS = ['phx_cc6', 'phx_wdt_state', 'phx_ktext_on', 'phx_ktext_hits',
        'phx_vm_faults', 'phx_dma_unsafe', 'phx_tlb_timeouts', 'phx_mem_quarantined']
RECOVERY_KEYS = ['phx_mem_quarantine_total', 'phx_mem_reclaimed']

def run(*args):
    return subprocess.check_output(args, stderr=subprocess.PIPE, timeout=10)

def main():
    result = {}
    for attempt in range(60):
        try:
            # The boot-injected driver registers BSD counters on its first client.
            # `layout` only reads registry properties/Hello; it never touches GPU registers.
            layout = run('/Users/Shared/gpu/phxctl/mesboot', 'layout').decode().strip()
            entries = plistlib.loads(run('/usr/sbin/ioreg', '-arc', 'PhxBringup', '-d1'))
            values = {k: int(run('/usr/sbin/sysctl', '-n', 'debug.' + k)) for k in KEYS}
            driver = entries[0]
            recovery = ({k: int(run('/usr/sbin/sysctl', '-n', 'debug.' + k)) for k in RECOVERY_KEYS}
                        if driver.get('phx-build') in (59, 60, 61, 62, 63) else None)
            result = {'build': driver.get('phx-build'), 'flight_ready': driver.get('phx-flight-ready'),
                      'tlb_timeout_us': driver.get('phx-tlb-timeout-us'),
                      'recovery': recovery,
                      'values': values, 'layout': layout, 'scope': 'boot_guards_and_logging'}
            if values['phx_wdt_state'] == 1 and values['phx_cc6'] == 0:
                break
        except Exception as exc:
            result = {'error': repr(exc), 'attempt': attempt + 1}
        time.sleep(2)
    # Import the installed recorder's safe sysctl/durable-write helpers.
    import rx16_karakutu as recorder
    boot = recorder.text_value('kern.bootsessionuuid')
    result.update(boot_id=boot, time=datetime.datetime.now().astimezone().isoformat())
    result['startup_disabled'] = Path('/Users/Shared/gpu/phxboot-off').exists()
    result['passed'] = (result.get('build') in (56, 57, 58, 59, 60, 61, 62, 63) and result.get('flight_ready') is True and
                        (result.get('build') == 56 or result.get('tlb_timeout_us') == 100000) and
                        result.get('values') == dict(zip(KEYS, [0, 1, 1, 0, 0, 0, 0, 0])) and
                        (result.get('build') not in (59, 60, 61, 62, 63) or result.get('recovery') == dict.fromkeys(RECOVERY_KEYS, 0)) and
                        result['startup_disabled'])
    raw = recorder.sysctl_bytes('debug.phx_flight_prev_raw')
    result['previous_raw_bytes'] = len(raw) if raw else 0
    result['previous_raw_sha256'] = hashlib.sha256(raw).hexdigest() if raw else None
    if not raw or len(raw) != 1048576:
        result['passed'] = False
    recorder.save_previous(boot)
    recorder.atomic_evidence(Path('/var/log/rx16_postboot.json'), (json.dumps(result, indent=2) + '\n').encode())

if __name__ == '__main__':
    # python -I excludes the script directory; add this root-owned installed directory only.
    import sys
    sys.path.insert(0, '/usr/local/libexec')
    main()
