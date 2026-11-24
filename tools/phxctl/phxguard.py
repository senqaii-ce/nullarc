#!/usr/bin/env python3
"""Everyday accelerated desktop guard (orch-72/73/74). Root LaunchDaemon local.phxguard, started only by phxboot.

While daily mode is on (/Users/Shared/gpu/phxboot-daily), phxboot writes /var/run/phxguard.mode ("<boot> daily" on an
accelerated boot, "<boot> off" on a GPU-off boot) and kickstarts this guard, on an accelerated boot before any GPU
work. The guard:
- streams the kernel log (e25's predicate) and, on an accelerated boot, reads the GPU safety counters every second;
  it writes /var/run/phxguard.ready "<boot> <mode> ready" only while its log reader is alive and, on an accelerated
  boot, every counter reads 0; phxboot waits for that before it touches the GPU;
- once phxboot's section of this boot (its "boot <id>" line) ends in "done", checks the GPU state and the E26
  profile; a mismatch blocks the re-arm and reboots GPU-off (an untested configuration);
- on integrity evidence (a safety counter not 0; kernel text-page corruption, apfs error 94 - B-65 included -, machine
  check, DMA SAFETY STOP): on an accelerated boot turns daily mode off (removes phxboot-daily), clears any arming and
  reboots once GPU-off (the owner agreed 2026-11-24); on a GPU-off boot it blocks the re-arm. Evidence arriving after
  an arming (in the shutdown) clears that arming again;
- a gap in its watching (reader ended, counter unreadable, its own error) blocks the re-arm;
- at SIGTERM keeps watching while it waits for the shutdown proof (kern.willshutdown turns 1 within SHUTDOWN_WAIT;
  SIGTERM alone also comes from `launchctl bootout`), watches GRACE seconds more, and only then arms the next
  accelerated boot, if it became ready, daily mode is on, the session was healthy, the journal is reliable, and there
  is no block - or the only blocks are from earlier boots and the owner asked in this boot (the Desktop button: his
  regular file in /Users/Shared with this boot id; it never replaces the shutdown proof). Arming: a fresh token in
  phxboot-daily-next, NVRAM phxfb-boot=1 (forced sync, read back), the preparation in the journal, a re-check of
  the reader and the counters, the same token in /var/db/phxguard.armed, and the journal's confirmation (armed true
  with that token); phxboot accepts the accelerated boot only when the two files and the confirmation agree and no
  block exists, so a guard killed or failing part way leaves a GPU-off boot. Evidence after the arming takes it back;
- ejects the Ventoy backup stick once after it auto-mounts after boot, in the first 10 minutes, in its own thread.
A previous boot that did not end through this guard (hang, panic, power loss, guard lost) blocks the automatic re-arm
until the owner asks for it.
"""
import json
import os
import plistlib
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid

G = '/Users/Shared/gpu'
KERNEL = ('process == "kernel" AND (eventMessage CONTAINS[c] "Text page corruption" OR eventMessage CONTAINS[c] '
          '"machine check" OR eventMessage CONTAINS[c] "error 94" OR eventMessage CONTAINS "DMA SAFETY STOP")')
KERNEL_BAD = re.compile(r'^\d{4}-\d\d-\d\d .*(Text page corruption|machine check|apfs_pagein.*error 94|DMA SAFETY STOP)',
                        re.I)
B65 = re.compile(r'apfs_pagein.*error 94 \(bluetoothd\)')
HEADER = re.compile(r'^== \d{4}-\d\d-\d\d \d\d:\d\d:\d\d phxboot$', re.M)    # phxboot's own, not "== load firmware =="
ZERO = ('phx_fence_rejects', 'phx_vm_faults', 'phx_hang_kills', 'phx_dma_unsafe', 'phx_tlb_timeouts',
        'phx_mem_quarantined', 'phx_mem_quarantine_total', 'phx_ktext_hits')
WANT = {'phx_ktext_on': 1, 'phx_gpu_state': 67, 'nvaccelfb': 1}
PROFILE = {'phxfb_alias': 0, 'nvaccel_iop_async': 1, 'nvaccel_iop_sse': 1, 'nvaccel_iop_vsync': 1,
           'nvaccel_surface_gpu_on': 1, 'phx_pm_ms': 250}
VENTOY = 'AF4BE632-C758-3E2D-A1B4-8AAD423E1528'
DONE_LIMIT, VENTOY_WINDOW, SHUTDOWN_WAIT, GRACE = 600, 600, 10.0, 5.0


class Paths:
    def __init__(self, gpu=G, run='/var/run', db='/var/db', log='/var/log', shared='/Users/Shared'):
        self.daily_on = os.path.join(gpu, 'phxboot-daily')
        self.nvfail = os.path.join(gpu, 'phxboot-nvfail')
        self.daily_next = os.path.join(gpu, 'phxboot-daily-next')
        self.block = os.path.join(gpu, 'phxboot-daily-block')
        self.mode = os.path.join(run, 'phxguard.mode')
        self.ready = os.path.join(run, 'phxguard.ready')
        self.journal = os.path.join(db, 'phxguard.json')
        self.armed = os.path.join(db, 'phxguard.armed')
        self.log = os.path.join(log, 'phxguard.log')
        self.boot_log = os.path.join(log, 'phxboot.log')
        self.request = os.path.join(shared, 'rx16-hizlandirma-istegi')


def run(*args, timeout=20):
    try:
        r = subprocess.run(list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           timeout=timeout, errors='replace')
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, repr(exc)


class System:
    """The real machine. Tests replace it."""

    def sysctl(self, name):
        code, text = run('/usr/sbin/sysctl', '-n', name)
        return text.strip() if code == 0 and text.strip() else None

    def boot(self):
        b = self.sysctl('kern.bootsessionuuid')
        try:
            return str(uuid.UUID(b)).upper() if b else None
        except ValueError:
            return None

    def stream(self):
        return subprocess.Popen(['/usr/bin/log', 'stream', '--style', 'compact', '--predicate', KERNEL],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                                errors='replace', bufsize=1)

    def nvram_arm(self):
        """True only when phxfb-boot reads back as 1 after a successful forced sync."""
        if run('/usr/sbin/nvram', 'phxfb-boot=1')[0] or run('/usr/sbin/nvram', 'IONVRAM-FORCESYNCNOW-PROPERTY=phxfb')[0]:
            return False
        code, text = run('/usr/sbin/nvram', 'phxfb-boot')
        return code == 0 and re.fullmatch(r'phxfb-boot\s+1\s*', text) is not None

    def nvram_clear(self):
        """True only when the forced sync worked and nvram says plainly that the variable is not found."""
        run('/usr/sbin/nvram', '-d', 'phxfb-boot')
        if run('/usr/sbin/nvram', 'IONVRAM-FORCESYNCNOW-PROPERTY=phxfb')[0]:
            return False
        code, text = run('/usr/sbin/nvram', 'phxfb-boot')
        return code != 0 and 'data was not found' in text

    def nvram_absent(self):
        """True only when reading phxfb-boot fails and says plainly that it is not found."""
        code, text = run('/usr/sbin/nvram', 'phxfb-boot')
        return code != 0 and 'data was not found' in text

    def sync(self):
        run('/bin/sync', timeout=60)

    def reboot(self):
        for _ in range(10):
            if run('/sbin/shutdown', '-r', 'now')[0] == 0:
                return True
            time.sleep(10)
        return False

    def console_uid(self):
        try:
            return os.stat('/dev/console').st_uid
        except OSError:
            return None

    def ventoy_mounted(self):
        code, text = run('/usr/sbin/diskutil', 'info', '-plist', '/Volumes/Ventoy')
        try:
            return code == 0 and plistlib.loads(text.encode()).get('VolumeUUID') == VENTOY
        except Exception:
            return False

    def eject_ventoy(self):
        return run('/usr/sbin/diskutil', 'eject', '/Volumes/Ventoy', timeout=120)[0] == 0


def write_atomic(path, text):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, path)


class Guard:
    def __init__(self, sys=None, paths=None, now=time.monotonic):
        self.sys, self.p, self.now = sys or System(), paths or Paths(), now
        self.boot = self.mode = None
        self.started = None
        self.stream_ok = False
        self.reader_alive = lambda: True          # main() puts the real reader thread here
        self.is_ready = False
        self.evidence, self.gaps, self.problems = [], [], []
        self.done = False               # phxboot finished an accelerated boot and the profile was checked
        self.ventoy_done, self.ventoy_at, self.ventoy_thread = False, None, None
        self.ended = self.armed = self.rebooting = False
        self.arming = False              # daily-next / NVRAM written, the armed record not yet
        self.block_size0 = 0
        self.journal_ok = True          # read and written without trouble; else no automatic arming
        self.start_blocked = False
        self.earlier_block = False      # an earlier boot left a block or a problem: only the owner's request lifts it
        self.lock = threading.RLock()

    # ---- records
    def log(self, text):
        try:
            with open(self.p.log, 'a') as f:
                f.write('%s %s\n' % (time.strftime('%F %T'), text))
        except OSError:
            pass

    def journal(self):
        """The boots so far; a missing journal is an empty history, a damaged one is a problem (no automatic arming)."""
        try:
            with open(self.p.journal) as f:
                j = json.load(f)
            if isinstance(j, dict) and isinstance(j.get('boots'), list) and \
                    all(isinstance(b, dict) for b in j['boots']):
                return j
            why = 'not the expected structure'
        except FileNotFoundError:
            return {'boots': []}
        except (OSError, ValueError) as exc:
            why = repr(exc)
        if self.journal_ok:
            self.journal_ok = False
            self.block('journal unreadable: ' + why)
        return {'boots': []}

    def save(self, **entry):
        with self.lock:
            j = self.journal()
            boots = [b for b in j['boots'] if b.get('boot') != self.boot]
            mine = next((b for b in j['boots'] if b.get('boot') == self.boot), {'boot': self.boot})
            mine.update(entry)
            boots.append(mine)
            try:
                write_atomic(self.p.journal, json.dumps({'boots': boots[-30:]}, indent=1))
                return True
            except OSError as exc:
                self.log('journal not written: %r' % exc)
                if self.journal_ok:
                    self.journal_ok = False
                    self.block('journal not written: %r' % exc)
                return False

    def block_size(self):
        try:
            return os.path.getsize(self.p.block)
        except OSError:
            return 0

    def block(self, why):
        self.log('re-arm blocked: ' + why)
        try:
            with open(self.p.block, 'a') as f:
                f.write('%s %s\n' % (time.strftime('%F %T'), why))
            self.sys.sync()
        except OSError as exc:
            self.log('block file not written: %r' % exc)
            if 'block file not written' not in self.problems:
                self.problems.append('block file not written')      # the decision holds without the file

    def disarm(self):
        with self.lock:
            for path in (self.p.daily_next, self.p.armed):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    self.block('arming file %s not removed: %r' % (path, exc))
            self.armed = False
            if not self.sys.nvram_clear():
                self.block('NVRAM phxfb-boot not verifiably cleared')
            self.sys.sync()

    # ---- start
    def start(self):
        self.boot = self.sys.boot()
        try:
            with open(self.p.mode) as f:
                boot, mode = f.read().split()
        except (OSError, ValueError):
            boot = mode = None
        if not self.boot or boot != self.boot or mode not in ('daily', 'off'):
            self.log('no valid mode for this boot (%r %r): nothing to watch, never arms' % (boot, mode))
            return False
        self.mode, self.started = mode, self.now()
        before = self.block_size()
        boots = self.journal()['boots']
        restarted = any(b.get('boot') == self.boot for b in boots)
        prev = [b for b in boots if b.get('boot') != self.boot]
        last = prev[-1] if prev else {}
        if prev and not last.get('ended') and os.path.exists(self.p.daily_on):
            self.block('the previous boot %s did not end through the guard (hang, panic, power loss or guard lost)'
                       % last.get('boot'))
        end = last.get('ended') or {}
        verified = bool(end.get('prepared')) and end.get('armed') is True and mode == 'daily'
        if last.get('evidence') or last.get('gaps') or end.get('unhealthy') or \
                (end.get('blocked') and not verified):
            self.earlier_block = True               # even if no block file could be written, until the owner asks
        self.start_blocked = self.block_size() > before
        self.earlier_block = self.earlier_block or before > 0 or self.start_blocked
        self.block_size0 = self.block_size()        # blocks found at the start belong to earlier boots
        state = self.nvram_state_this_boot()
        if state:
            self.problems.append(state)
            self.log(state)
        if mode == 'off' and not self.sys.nvram_absent():
            self.problems.append('NVRAM phxfb-boot not verifiably absent on this GPU-off boot')
            self.log(self.problems[-1])
        self.save(mode=mode, started=time.time(), ended=None)
        self.log('started: boot %s mode %s' % (self.boot, mode))
        if restarted:
            self.gap('the guard restarted within this boot')    # its watch was interrupted: no arming this boot
        return True

    def nvram_state_this_boot(self):
        """None when phxboot's records show a verified NVRAM state for this boot, else why not (orch-80/81): its
        failure marker naming this boot, a failure line in its section of this boot, and - when that cannot be read,
        the section is missing, or on a GPU-off boot the positive line "NVRAM verified clear" is absent - uncertain."""
        try:
            with open(self.p.nvfail) as f:
                if f.read().split()[:1] == [self.boot]:
                    return 'phxboot could not verify its NVRAM clear in this boot (marker)'
        except FileNotFoundError:
            pass
        except OSError as exc:
            return 'NVRAM state of this boot uncertain: marker unreadable %r' % exc
        try:
            with open(self.p.boot_log, errors='replace') as f:
                text = f.read()[-200000:]
        except OSError as exc:
            return 'NVRAM state of this boot uncertain: phxboot log unreadable %r' % exc
        at = text.rfind('\nboot %s\n' % self.boot)
        if at < 0:
            return "NVRAM state of this boot uncertain: no phxboot section for this boot"
        section = text[at + 1:]
        nxt = HEADER.search(section)
        section = section if nxt is None else section[:nxt.start()]
        if re.search(r'^NVRAM (forced sync failed|phxfb-boot still answers|read unclear)|NVRAM clear not verified',
                     section, re.M):
            return 'phxboot could not verify its NVRAM clear in this boot (log)'
        if self.mode == 'off' and not re.search(r'^NVRAM verified clear$', section, re.M):
            return 'NVRAM state of this boot uncertain: no "NVRAM verified clear" from phxboot'
        return None

    def ready(self):
        """Reader alive and its stream started, and on an accelerated boot every counter 0: phxboot may go on."""
        if not (self.stream_ok and self.reader_alive()) or self.evidence or self.gaps:
            return False
        if self.mode == 'daily' and (self.start_blocked or self.earlier_block or self.problems or not self.journal_ok):
            return False                             # an accelerated boot does not start over an earlier problem
        if self.mode == 'daily' and any(self.sys.sysctl('debug.' + n) != '0' for n in ZERO):
            return False
        try:
            write_atomic(self.p.ready, '%s %s ready\n' % (self.boot, self.mode))
        except OSError:
            return False
        self.is_ready = True
        self.log('ready')
        return True

    # ---- watching
    def gap(self, why):
        with self.lock:
            if why in self.gaps:
                return
            self.log('gap in watching: ' + why)
            self.gaps.append(why)
            self.block('watching interrupted: ' + why)
            if self.armed:
                self.log('watching lost after the arming: disarmed')
                self.disarm()
                self.save(ended={'how': 'disarmed in the shutdown', 'armed': False, 'why': why})
            self.save(gaps=self.gaps)

    def found(self, why):
        """Integrity evidence; also after an arming, which it takes back."""
        with self.lock:
            if why in self.evidence:
                return
            self.evidence.append(why)
            self.log('INTEGRITY: ' + why)
            self.save(evidence=self.evidence)
            if self.armed or self.arming:
                self.log('evidence during or after the arming: disarmed')
                self.arming = False
                self.disarm()
                self.save(ended={'how': 'disarmed in the shutdown', 'armed': False, 'blocked': True, 'why': why})
            if self.mode == 'daily':
                # daily mode off until the owner turns it on again with Claude; one GPU-off reboot
                try:
                    os.remove(self.p.daily_on)
                except FileNotFoundError:
                    pass
                except OSError as exc:              # recorded; the disarm and the reboot still happen
                    self.problems.append('daily mode flag not removed: %r' % exc)
                    self.log('daily mode flag not removed: %r' % exc)
                self.block('integrity evidence on an accelerated boot, daily mode turned off: ' + why)
                self.disarm()
                if not self.ended:
                    self.save(ended={'how': 'integrity reboot', 'armed': False, 'blocked': True, 'why': why})
                    self.ended = True
                if not self.rebooting:
                    self.rebooting = True
                    self.log('rebooting GPU-off')
                    self.sys.reboot()
            else:
                self.block('integrity evidence on a GPU-off boot: ' + why)

    def line(self, text):
        if text.startswith('Filtering the log data'):
            self.stream_ok = True
            return
        if KERNEL_BAD.match(text):
            self.found(('B-65 ' if B65.search(text) else '') + 'kernel: ' + text[:220])

    def counters(self):
        for n in ZERO:
            v = self.sys.sysctl('debug.' + n)
            if v is None:
                self.gap('counter %s unreadable' % n)
            elif v != '0':
                self.found('%s=%s' % (n, v))

    def phxboot_done(self):
        """phxboot's section of THIS boot (from its "boot <id>" line): True when it ends in 'done' without a failure,
        False on a failure, None while unknown."""
        try:
            with open(self.p.boot_log, errors='replace') as f:
                text = f.read()[-200000:]
        except OSError:
            return None
        mark = '\nboot %s\n' % self.boot
        at = text.rfind(mark)
        if at < 0:
            return None
        section = text[at + 1:]
        nxt = HEADER.search(section)
        section = section if nxt is None else section[:nxt.start()]
        if re.search(r'^(M2 failed|bring-up failed|previous attempt did not finish)', section, re.M):
            return False
        return True if re.search(r'^done \d', section, re.M) else None

    def profile(self):
        bad = ['%s=%s' % (n, self.sys.sysctl('debug.' + n)) for n, w in list(WANT.items()) + list(PROFILE.items())
               if self.sys.sysctl('debug.' + n) != str(w)]
        if bad:
            with self.lock:
                self.block('accelerated boot not in the E26 profile: ' + ', '.join(bad))
                self.disarm()
                self.save(ended={'how': 'profile reboot', 'armed': False, 'why': bad})
                self.ended = self.rebooting = True
            self.log('profile mismatch %s: rebooting GPU-off' % bad)
            self.sys.reboot()
            return False
        self.log('accelerated desktop in the E26 profile')
        return True

    def tick(self):
        if self.ended:
            return
        if self.mode == 'daily':
            self.counters()
            if not self.done and not self.ended:
                state = self.phxboot_done()
                if state is True:
                    self.done = self.profile()
                elif state is False:
                    self.problems.append('phxboot failed this boot')
                    self.done = True        # phxboot itself reboots GPU-off and blocks
                elif self.now() - self.started > DONE_LIMIT:
                    self.gap('phxboot not done after %d s' % DONE_LIMIT)
                    self.done = True
        self.ventoy()

    def ventoy(self):
        """Once, in its own thread, so a slow diskutil never holds up the counters."""
        if self.ventoy_done or (self.ventoy_thread and self.ventoy_thread.is_alive()):
            return
        if self.now() - self.started > VENTOY_WINDOW:
            self.ventoy_done = True
            return
        if self.ventoy_at is not None and self.now() - self.ventoy_at < 5:
            return
        self.ventoy_at = self.now()

        def work():
            if self.sys.ventoy_mounted():
                self.ventoy_done = True
                self.log('Ventoy ejected' if self.sys.eject_ventoy() else 'Ventoy eject failed')
        self.ventoy_thread = threading.Thread(target=work, daemon=True)
        self.ventoy_thread.start()

    # ---- the end
    def request(self):
        """The owner's Desktop request for this boot: opened once without following links; on that descriptor a
        regular file of the console user (not root), at most 100 bytes, holding this boot id."""
        try:
            fd = os.open(self.p.request, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return False
        except OSError:                             # a link or anything else that is not his file: gone, ignored
            try:
                os.unlink(self.p.request)
            except OSError:
                pass
            return False
        try:
            st = os.fstat(fd)
            data = os.read(fd, 101) if stat.S_ISREG(st.st_mode) and st.st_size <= 100 else b''
        except OSError:
            st, data = None, b''
        finally:
            os.close(fd)
        try:
            os.unlink(self.p.request)
        except OSError:
            pass
        owner = self.sys.console_uid()
        return bool(st and owner and st.st_uid == owner and len(data) <= 100 and
                    data.decode('ascii', 'replace').split()[:1] == [self.boot])

    def watch_for(self, seconds, until=None, step=0.25):
        """Keep watching (reader alive, counters on an accelerated boot; kernel lines come from the reader thread) for
        up to `seconds` real seconds or until `until()`; returns whether until() came true."""
        end = time.monotonic() + seconds
        while True:
            if until is not None and until():
                return True
            if time.monotonic() >= end:
                return False
            if not self.reader_alive():
                self.gap('kernel log reader ended in the shutdown')
            elif self.mode == 'daily':
                self.counters()
            time.sleep(step)

    def verdict(self, asked, down):
        """Why the next boot must stay GPU-off ([] when it may be accelerated)."""
        daily_on = os.path.exists(self.p.daily_on)
        blocked = os.path.exists(self.p.block) or self.earlier_block
        if self.mode == 'daily' and self.phxboot_done() is False and 'phxboot failed this boot' not in self.problems:
            self.problems.append('phxboot failed this boot')
        if self.block_size() > self.block_size0 and 'blocked during this session' not in self.problems:
            self.problems.append('blocked during this session')
        self.journal()                                  # a damaged journal now also counts
        healthy = self.is_ready and self.journal_ok and not self.evidence and not self.gaps and \
            not self.problems and (self.mode == 'off' or self.done)
        why = []
        if not daily_on:
            why.append('daily mode off')
        if not self.is_ready:
            why.append('the guard never became ready')
        if not self.journal_ok:
            why.append('journal not reliable')
        if not healthy:
            why.append('session not healthy: %s' % (self.evidence + self.gaps + self.problems or ['phxboot not done']))
        if not down:
            why.append('no verified system shutdown (kern.willshutdown stayed 0)')
        if blocked and not asked:
            why.append('blocked until the owner asks')
        return why, healthy, blocked

    def finish(self):
        """SIGTERM. Watch while waiting for the shutdown proof, watch GRACE seconds more, and only then arm: the
        daily-next token, NVRAM (verified), the journal, a short pause for integrity lines already on their way, and
        the armed record as the last atomic step. A guard killed before that step leaves an arming phxboot refuses
        (GPU-off). A block from earlier boots stays recorded in the journal until an arming the owner asked for."""
        asked = self.request()
        down = self.watch_for(SHUTDOWN_WAIT, until=lambda: self.sys.sysctl('kern.willshutdown') == '1')
        with self.lock:
            if self.ended:
                return False
            why, healthy, blocked = self.verdict(asked, down)
        if not why:
            self.watch_for(GRACE)
        with self.lock:
            if self.ended:
                return False
            if not why:
                why, healthy, blocked = self.verdict(asked, down)
            if not why:
                token = '%s %s' % (self.boot, uuid.uuid4())
                try:
                    if os.path.exists(self.p.block):
                        os.remove(self.p.block)             # earlier boots' blocks; the owner asked
                    self.arming = True
                    write_atomic(self.p.daily_next, token + '\n')
                    self.sys.sync()
                    if not self.sys.nvram_arm():
                        raise OSError('NVRAM arming failed or not verified')
                    # the preparation, apart: an earlier block stays until the next boot shows that phxboot
                    # accepted both tokens (start(): mode daily after a prepared arming)
                    if not self.save(ended={'how': 'sigterm', 'shutdown': down, 'asked': asked, 'armed': False,
                                            'prepared': token.split()[1], 'unhealthy': False,
                                            'blocked': bool(blocked), 'why': []}):
                        raise OSError('journal not written')
                except OSError as exc:
                    why.append('arming failed: %s' % exc)
        if not why:
            time.sleep(0.3)                     # integrity lines already on their way reach found() first
        with self.lock:
            if not why and self.arming:
                if not self.reader_alive():                     # re-checked right before the last step
                    self.gap('kernel log reader ended during the arming')
                elif self.mode == 'daily':
                    self.counters()
            if not why and self.arming and not self.evidence and not self.gaps and not self.problems:
                try:
                    write_atomic(self.p.armed, token + '\n')
                    self.sys.sync()
                    # the confirmation phxboot also matches the tokens against: without it the arming is void
                    if not self.save(ended={'how': 'sigterm', 'shutdown': down, 'asked': asked, 'armed': True,
                                            'prepared': token.split()[1], 'unhealthy': False,
                                            'blocked': bool(blocked), 'why': []}):
                        raise OSError('journal not written after the armed record')
                    self.armed = True
                except OSError as exc:
                    why.append('armed record or its journal entry not written: %s' % exc)
            elif not why:
                why.append('integrity evidence or a lost watch during the arming')
            self.arming = False
            if not self.armed:
                # not armed: the next boot needs the owner's request too when anything was wrong, including a
                # watch that ended without the shutdown proof
                self.save(ended={'how': 'sigterm', 'shutdown': down, 'asked': asked, 'armed': False,
                                 'unhealthy': not healthy, 'blocked': bool(blocked) or not healthy or not down,
                                 'why': why})
                if os.path.exists(self.p.daily_next) or os.path.exists(self.p.armed) or \
                        any(w.startswith(('arming failed', 'armed record', 'integrity evidence')) for w in why):
                    self.disarm()
            self.log('end: %s' % ('next boot accelerated' if self.armed else 'next boot GPU-off: ' + '; '.join(why)))
            self.ended = True
            return self.armed


def main(system=None, paths=None):
    g = Guard(system, paths)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if not g.start():
        stop.wait()
        return 0
    try:
        proc = g.sys.stream()
    except OSError as exc:
        g.gap('kernel log stream did not start: %r' % exc)
        proc = None

    def reader():
        for text in proc.stdout:
            g.line(text.rstrip('\n'))

    if proc:
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        g.reader_alive = lambda: t.is_alive() and proc.poll() is None
    else:
        g.reader_alive = lambda: False
    while not stop.wait(1.0):
        try:
            if proc and not g.reader_alive():
                g.gap('kernel log reader ended (%s)' % proc.poll())
                proc = None
            if not g.is_ready:
                g.ready()
            g.tick()
        except Exception as exc:            # its own failure: no re-arm
            g.gap('guard error %r' % exc)
    try:
        g.finish()
    except Exception as exc:
        g.log('finish failed: %r' % exc)
        g.disarm()
        g.save(ended={'how': 'sigterm', 'armed': False, 'why': ['finish failed: %r' % exc]})
    return 0


if __name__ == '__main__':
    sys.exit(main())
