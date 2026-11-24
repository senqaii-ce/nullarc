#!/usr/bin/env python3
"""Everyday accelerated desktop: install, watch, status, disable, uninstall (orch-72/73/74). Run by Claude as the
user; root steps go through `sudo -n` (the owner types `! sudo -v` first).

  phxdaily.py status      what is installed, armed, blocked; the guard's last boots
  phxdaily.py install     needs: AC power, a fresh verified USB backup, the kill switch, a known phxboot, a committed
                          tools/phxctl. Installs phxboot.sh (daily branch), phxguard.py, its LaunchDaemon, the E26
                          profile, turns daily mode on and puts the owner's request button on the Desktop. Arms
                          nothing. A failure part way puts everything back (pre-E25 phxboot, guard removed, daily
                          off, NVRAM cleared) and reports what could not be put back.
  phxdaily.py watch-now   checks that this boot really is GPU-off, then starts the guard for it; the guard decides
                          at the next restart
  phxdaily.py disable     daily mode off, any arming cleared (the next boot is GPU-off)
  phxdaily.py uninstall   disable, remove the guard, and put the pre-E25 phxboot back (b816cce5)
"""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / 'tools/phxctl'
OLD_SHA = 'b816cce583c920692596e6f3494bb86356f9f05f66af2bde13cb129c710fd783'     # pre-E25 phxboot


def sh(*args, timeout=60):
    try:
        r = subprocess.run([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, timeout=timeout)
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, repr(exc)


def digest(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def real_backup_problems():
    sys.path.insert(0, str(Path.home() / 'rx16-build/out/screen-e25-r2-0b1ea2a-20261122'))
    sys.dont_write_bytecode = True
    import backup
    return backup.problems()


class Box:
    """Where things go and how commands run; tests give temp paths and a fake root."""

    def __init__(self, g='/Users/Shared/gpu', plist='/Library/LaunchDaemons/local.phxguard.plist',
                 desktop=Path.home() / 'Desktop/Hizlandirmayi-Ac.command', run='/var/run', db='/var/db',
                 boot_log='/var/log/phxboot.log',
                 old=Path.home() / 'rx16-build/out/screen-e26-r5-0b1ea2a-20261124/phxboot.sh.before',
                 agent=Path.home() / 'Library/LaunchAgents/local.rx16-backup-reminder.plist',
                 root=None, user=sh, backup_problems=real_backup_problems):
        self.g, self.plist, self.desktop = Path(g), Path(plist), Path(desktop)
        self.run, self.db, self.boot_log, self.old = Path(run), Path(db), Path(boot_log), Path(old)
        self.root = root or (lambda *a, **k: sh('/usr/bin/sudo', '-n', *a, **k))
        self.user, self.backup_problems = user, backup_problems
        self.label = 'system/local.phxguard'
        self.agent, self.agent_label = Path(agent), 'gui/%d/local.rx16-backup-reminder' % os.getuid()
        self.files = (('phxboot.sh', self.g / 'phxboot.sh', '755'), ('phxguard.py', self.g / 'phxguard.py', '644'),
                      ('phxboot-daily-profile', self.g / 'phxboot-daily-profile', '644'),
                      ('local.phxguard.plist', self.plist, '644'))

    def boot(self):
        return self.user('/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid')[1].strip()


def preconditions(b):
    bad = []
    if 'AC Power' not in b.user('/usr/bin/pmset', '-g', 'batt')[1]:
        bad.append('not on AC power')
    bad += ['backup: %s' % p for p in b.backup_problems()]
    if not (b.g / 'phxboot-off').exists():
        bad.append('the kill switch phxboot-off is missing')
    have = digest(b.g / 'phxboot.sh')
    if have != OLD_SHA and have != digest(SRC / 'phxboot.sh'):
        bad.append('installed phxboot.sh has unknown content %s' % (have or 'none')[:8])
    if digest(b.old) != OLD_SHA:
        bad.append('the saved pre-E25 phxboot (the way back) is not intact')
    if b.root('/usr/bin/true')[0]:
        bad.append('no sudo (the owner types ! sudo -v)')
    code, text = b.user('/usr/bin/git', '-C', REPO, 'status', '--porcelain', '--', 'tools/phxctl')
    if code or text.strip():
        bad.append('tools/phxctl has uncommitted changes')
    return bad


def nvram_cleared(b):
    """Clear NVRAM phxfb-boot; [] only when the forced sync worked and nvram says plainly it is not found."""
    b.root('/usr/sbin/nvram', '-d', 'phxfb-boot')
    if b.root('/usr/sbin/nvram', 'IONVRAM-FORCESYNCNOW-PROPERTY=phxfb')[0]:
        return ['NVRAM forced sync failed: phxfb-boot not verifiably cleared']
    code, text = b.user('/usr/sbin/nvram', 'phxfb-boot')
    if code == 0 or 'data was not found' not in text:
        return ['NVRAM phxfb-boot still set or unreadable: %s' % text.strip()[:80]]
    return []


UNLOAD_WAIT = 45        # the guard's ExitTimeOut (30 s) and a margin: a running guard first finishes its shutdown


def service_gone(run, label, seconds=None):
    """After a bootout: wait until launchd no longer knows the service (a running one is SIGTERMed and finishes
    first; a bootstrap before that fails with 5: Input/output error, seen 2026-11-24 16:18). Every query and every
    pause gets only what is left of the limit."""
    end = time.monotonic() + (UNLOAD_WAIT if seconds is None else seconds)
    while True:
        left = end - time.monotonic()
        if left <= 0:
            return False
        code, text = run('/bin/launchctl', 'print', label, timeout=left)
        if code and ('Could not find service' in text or code == 113):
            return True
        left = end - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(1.0, left))


def guard_gone(b, seconds=None):
    return service_gone(b.root, b.label, seconds)


def put_back(b):
    """Everything to the GPU-off state with the pre-E25 phxboot; returns what could not be put back."""
    bad = []
    code, text = b.root('/bin/launchctl', 'bootout', b.label)
    if code and 'No such process' not in text and 'Could not find service' not in text and code != 113:
        bad.append('guard bootout failed: %s' % text.strip()[:160])
    elif not guard_gone(b):
        bad.append('the guard did not unload within %d s' % UNLOAD_WAIT)
    for path in (b.g / 'phxboot-daily', b.g / 'phxboot-daily-next', b.db / 'phxguard.armed', b.plist,
                 b.g / 'phxguard.py', b.g / 'phxboot-daily-profile'):
        if b.root('/bin/rm', '-f', path)[0] or path.exists():
            bad.append('%s not removed' % path)
    bad += nvram_cleared(b)
    if digest(b.g / 'phxboot.sh') != OLD_SHA:
        if digest(b.old) != OLD_SHA:
            bad.append('the saved pre-E25 phxboot is not intact: phxboot.sh NOT restored')
        else:
            code, text = b.root('/usr/bin/install', '-o', 'root', '-g', 'wheel', '-m', '755', b.old, b.g / 'phxboot.sh')
            if code or digest(b.g / 'phxboot.sh') != OLD_SHA:
                bad.append('phxboot.sh NOT restored: %s' % text.strip()[:160])
    for path in (b.desktop, b.agent):
        if path == b.agent:
            b.user('/bin/launchctl', 'bootout', b.agent_label)
            if not service_gone(b.user, b.agent_label):
                bad.append('backup reminder did not unload within %d s' % UNLOAD_WAIT)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            bad.append('%s not removed: %r' % (path, exc))
    return bad


def install(b):
    bad = preconditions(b)
    if bad:
        return bad

    def failed(why):
        return [why] + ['put back: ' + p for p in put_back(b)]

    for name, target, mode in b.files:
        code, text = b.root('/usr/bin/install', '-o', 'root', '-g', 'wheel', '-m', mode, SRC / name, target)
        if code or digest(target) != digest(SRC / name):
            return failed('%s not installed: %s' % (target, text.strip()[:200]))
    b.root('/bin/launchctl', 'bootout', b.label)
    if not guard_gone(b):
        return failed('the running guard did not unload within %d s' % UNLOAD_WAIT)
    code, text = b.root('/bin/launchctl', 'bootstrap', 'system', b.plist)
    if code:
        return failed('guard not loaded: %s' % text.strip()[:200])
    code, text = b.root('/usr/bin/touch', b.g / 'phxboot-daily')
    if code or not (b.g / 'phxboot-daily').exists():
        return failed('daily mode not turned on: %s' % text.strip()[:200])
    try:
        shutil.copyfile(str(SRC / 'Hizlandirmayi-Ac.command'), str(b.desktop))
        b.desktop.chmod(0o755)
    except OSError as exc:
        return failed('Desktop button not placed: %r' % exc)
    # the stale-backup reminder for days without a Claude session (orch-74), a user LaunchAgent
    try:
        b.agent.parent.mkdir(parents=True, exist_ok=True)
        b.agent.write_text((SRC / 'local.rx16-backup-reminder.plist').read_text()
                           .replace('<string>SCRIPT</string>', '<string>%s</string>' % (SRC / 'backup_reminder.sh')))
    except OSError as exc:
        return failed('backup reminder not placed: %r' % exc)
    b.user('/bin/launchctl', 'bootout', b.agent_label)
    if not service_gone(b.user, b.agent_label):
        return failed('backup reminder did not unload within %d s' % UNLOAD_WAIT)
    code, text = b.user('/bin/launchctl', 'bootstrap', b.agent_label.rsplit('/', 1)[0], b.agent)
    if code:
        return failed('backup reminder not loaded: %s' % text.strip()[:200])
    return []


def gpu_off_now(b):
    """This boot really is the firmware-framebuffer one (orch-75): the GPU in its off state (phx_gpu_state 64), an
    IONDRVFramebuffer driving the panel, no PhxAMDFB, the accelerator not armed. A failed read stops."""
    bad = []
    code, text = b.user('/usr/sbin/sysctl', '-n', 'debug.phx_gpu_state')
    if code or text.strip() != '64':
        bad.append('phx_gpu_state is %r, not 64' % (text.strip() if code == 0 else 'unreadable'))
    code, text = b.user('/usr/sbin/ioreg', '-rc', 'IONDRVFramebuffer', '-d0')
    if code or 'IONDRVFramebuffer' not in text:
        bad.append('no IONDRVFramebuffer (or ioreg failed)')
    code, text = b.user('/usr/sbin/ioreg', '-rc', 'PhxAMDFB', '-d0')
    if code or 'PhxAMDFB' in text:
        bad.append('PhxAMDFB is on the panel (or ioreg failed)')
    code, text = b.user('/usr/sbin/sysctl', '-n', 'debug.nvaccelfb')
    if not ((code == 0 and text.strip() == '0') or (code != 0 and "unknown oid 'debug.nvaccelfb'" in text)):
        bad.append('the accelerator is armed or unreadable (nvaccelfb: %s)' % text.strip()[:80])
    return bad


def nvram_failed_this_boot(b, boot):
    """Why this GPU-off boot cannot be watched for an arming (orch-80/81): phxboot's failure marker naming it, its
    section of this boot unreadable, missing, with a failure line or without "NVRAM verified clear", or NVRAM not
    verifiably clear right now."""
    bad = []
    try:
        if (b.g / 'phxboot-nvfail').read_text().split()[:1] == [boot]:
            bad.append("phxboot's NVRAM clear failed in this boot (marker)")
    except FileNotFoundError:
        pass
    except OSError as exc:
        bad.append('NVRAM state uncertain: marker unreadable %r' % exc)
    try:
        text = b.boot_log.read_text(errors='replace')[-200000:]
    except OSError as exc:
        text = None
        bad.append('NVRAM state uncertain: phxboot log unreadable %r' % exc)
    if text is not None:
        at = text.rfind('\nboot %s\n' % boot)
        if at < 0:
            bad.append('NVRAM state uncertain: no phxboot section for this boot')
        else:
            section = text[at + 1:]
            m = re.search(r'^== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d phxboot$', section, re.M)
            section = section if m is None else section[:m.start()]
            if re.search(r'^NVRAM (forced sync failed|phxfb-boot still answers|read unclear)|NVRAM clear not verified',
                         section, re.M):
                bad.append("phxboot's NVRAM clear failed in this boot (log)")
            elif not re.search(r'^NVRAM verified clear$', section, re.M):
                bad.append('NVRAM state uncertain: no "NVRAM verified clear" from phxboot in this boot')
    code, text = b.user('/usr/sbin/nvram', 'phxfb-boot')
    if code == 0 or 'data was not found' not in text:
        bad.append('NVRAM phxfb-boot is not verifiably clear now')
    return bad


def watch_now(b):
    boot = b.boot()
    if len(boot) != 36:
        return ['no boot id']
    if not (b.g / 'phxboot-daily').exists():
        return ['daily mode is off']
    bad = gpu_off_now(b) + nvram_failed_this_boot(b, boot)
    if bad:
        return bad
    code, text = b.root('/bin/sh', '-c', 'printf "%s off\\n" "$1" > "$2"', 'sh', boot, b.run / 'phxguard.mode')
    if code:
        return ['mode not written: %s' % text.strip()[:200]]
    b.root('/bin/rm', '-f', b.run / 'phxguard.ready')
    code, text = b.root('/bin/launchctl', 'kickstart', b.label)
    if code:
        return ['guard not started: %s' % text.strip()[:200]]
    for _ in range(30):
        try:
            if (b.run / 'phxguard.ready').read_text().split() == [boot, 'off', 'ready']:
                return []
        except OSError:
            pass
        time.sleep(1)
    return ['guard did not report ready']


def disable(b):
    bad = []
    for path in (b.g / 'phxboot-daily', b.g / 'phxboot-daily-next', b.db / 'phxguard.armed'):
        if b.root('/bin/rm', '-f', path)[0] or path.exists():
            bad.append('%s not removed' % path)
    bad += nvram_cleared(b)
    return bad


def status(b):
    s = {'boot': b.boot(), 'daily_on': (b.g / 'phxboot-daily').exists(),
         'armed_file': (b.g / 'phxboot-daily-next').exists(),
         'nvram_armed': b.user('/usr/sbin/nvram', 'phxfb-boot')[0] == 0, 'kill_switch': (b.g / 'phxboot-off').exists(),
         'guard_loaded': b.user('/bin/launchctl', 'print', b.label)[0] == 0}
    for name, target, _ in b.files:
        s[target.name] = 'repo' if digest(target) == digest(SRC / name) else (digest(target) or 'none')[:8]
    try:
        s['block'] = (b.g / 'phxboot-daily-block').read_text().splitlines()[-5:]
    except OSError:
        s['block'] = []
    try:
        s['journal'] = json.loads((b.db / 'phxguard.json').read_text())['boots'][-3:]
    except (OSError, ValueError, KeyError):
        s['journal'] = []
    return s


def main(argv):
    if len(argv) != 2 or argv[1] not in ('status', 'install', 'watch-now', 'disable', 'uninstall'):
        print(__doc__)
        return 64
    b = Box()
    if argv[1] == 'status':
        print(json.dumps(status(b), indent=1, ensure_ascii=False))
        return 0
    bad = {'install': install, 'watch-now': watch_now, 'disable': disable, 'uninstall': put_back}[argv[1]](b)
    print(json.dumps({'ok': not bad, 'reasons': bad}, indent=1, ensure_ascii=False))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
