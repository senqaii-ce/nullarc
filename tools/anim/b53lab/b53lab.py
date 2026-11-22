#!/usr/bin/env python3
"""B-53 experiment (orchestrator orch-13/14): find what stalls Safari's page and what revives it.

  b53lab.py RUNDIR dry     open the page and log beacons for 20 s; sends no input
  b53lab.py RUNDIR run     2 min without input, then E12's steps one by one until a stall (at most 20 min)

A stall is a visible page of the same document whose timer beacons keep coming while a rAF counter that had advanced
stands still for 5 s. The observer stops input by holding Shift for a second (rAF may run while the panel is stale).
On a stall: input stops at once, a sound plays (take two photos a few seconds apart), 60 s hands off; if it is still
stalled, one 45 s wintest. The page stays open. RUNDIR holds userdriver and wintest. Started by hand, never at login.
"""
import ctypes
import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
STEPS = ('mission control', 'app windows', 'space right/left', 'scroll down', 'cmd-tab', 'scroll up',
         'notification center', 'control center', 'scroll fast')


class Detector:
    """Follows one document's beacons. `stalled` is the current state, `tripped` stays set after the first stall."""
    STALL_S = 5.0
    GAP_S = 3.0

    def __init__(self, emit):
        self.emit = emit
        self.doc = self.raf = self.since = self.last = None
        self.advanced = self.gap = self.stalled = self.tripped = False
        self.vis = None

    def beacon(self, now, b):
        if self.last is not None and now - self.last > self.GAP_S:
            self.since = now                    # a stall must be observed for 5 s without a gap
        if self.gap:
            self.gap = False
            self.emit('measurement gap over')
        self.last = now
        doc, raf, vis = b.get('doc'), b.get('raf'), b.get('vis')
        if doc != self.doc:
            self.emit('document %s -> %s' % (self.doc, doc))
            self.doc, self.raf, self.since = doc, raf, now
            self.advanced = self.stalled = False
        if vis != self.vis:
            self.emit('visibility %s -> %s' % (self.vis, vis))
            self.vis = vis
        if raf != self.raf:
            if self.stalled:
                self.emit('rAF RESUMED at %s' % raf)
            self.raf, self.since = raf, now
            self.advanced, self.stalled = True, False
        elif vis != 'visible':
            self.since = now
        elif self.advanced and not self.stalled and now - self.since >= self.STALL_S:
            self.stalled = self.tripped = True
            self.emit('STALL rAF %s unchanged for %.1f s, last rAF at %s' % (raf, now - self.since, b.get('rafAt')))

    def poll(self, now):
        if self.last is not None and not self.gap and now - self.last > self.GAP_S:
            self.gap = True
            self.emit('measurement gap: no beacon for %.1f s' % (now - self.last))


def make_server(page, on_beacon, port=PORT):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == '/beacon':
                on_beacon(dict(urllib.parse.parse_qsl(url.query)))
                self.send_response(204)
                self.send_header('Content-Length', '0')
                self.end_headers()
            elif url.path == '/b53.html':
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(page)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(page)
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def shift_probe():
    cg = ctypes.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics')
    cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
    cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int32]
    return lambda: bool(cg.CGEventSourceFlagsState(1) & 0x20000)    # HID system state, Shift


class Observer:
    """One mark for each hold of Shift of at least a second."""
    def __init__(self, probe):
        self.probe = probe
        self.down = None
        self.fired = False
        self.marks = 0

    def poll(self, now):
        if not self.probe():
            self.down, self.fired = None, False
            return False
        if self.down is None:
            self.down = now
        if self.fired or now - self.down < 1.0:
            return False
        self.fired = True
        self.marks += 1
        return True


class Lab:
    def __init__(self, rundir, probe=None):
        self.dir = rundir
        self.lock = threading.RLock()
        self.events = open(os.path.join(rundir, 'events.log'), 'a')
        self.beacons = open(os.path.join(rundir, 'beacons.jsonl'), 'a')
        self.det = Detector(self.event)
        self.obs = Observer(probe or shift_probe())

    def event(self, text):
        now = time.time()
        line = '%s.%03d %s' % (time.strftime('%T', time.localtime(now)), now % 1 * 1000, text)
        with self.lock:
            self.events.write(line + '\n')
            self.events.flush()
        print(line, flush=True)

    def on_beacon(self, b):
        with self.lock:
            self.det.beacon(time.monotonic(), b)
            self.beacons.write(json.dumps(dict(b, recv=time.time(), stalled=self.det.stalled)) + '\n')
            self.beacons.flush()

    def stop_wanted(self):
        return self.det.tripped or self.obs.marks > 0

    def tick(self):
        now = time.monotonic()
        with self.lock:
            self.det.poll(now)
        if self.obs.poll(now):
            self.event('OBSERVER mark %d (Shift)' % self.obs.marks)

    def wait(self, seconds, stoppable=True):
        end = time.monotonic() + seconds
        while True:
            self.tick()
            if stoppable and self.stop_wanted():
                return False
            if time.monotonic() >= end:
                return True
            time.sleep(0.05)

    def spawn(self, label, argv, stoppable=True):
        if stoppable and self.stop_wanted():
            return False
        self.event('begin ' + label)
        with open(os.path.join(self.dir, 'children.log'), 'a') as out:
            p = subprocess.Popen(argv, stdout=out, stderr=out)
            try:
                while p.poll() is None:
                    self.tick()
                    if stoppable and self.stop_wanted():
                        self.event('cut ' + label)
                        return False
                    time.sleep(0.05)
            finally:
                if p.poll() is None:
                    p.terminate()           # userdriver releases its keys on SIGTERM
                    try:
                        p.wait(5)
                    except subprocess.TimeoutExpired:
                        p.kill()
        self.event('end %s rc=%d' % (label, p.returncode))
        return True

    def tool(self, name):
        return os.path.join(self.dir, name)

    def home(self):
        return (self.spawn('home: open Safari', ['/usr/bin/open', '-a', 'Safari']) and self.wait(1)
                and self.spawn('home: fit Safari', [self.tool('userdriver'), 'fit', 'Safari']))

    def burst(self, stoppable=True):
        return self.spawn('wintest 45 s', ['/bin/launchctl', 'asuser', str(os.getuid()), '/usr/bin/env',
                                          'WT_MODE=plain', self.tool('wintest'), '45'], stoppable)

    def visit(self, n):
        op, prefs = '/usr/bin/open', 'x-apple.systempreferences:com.apple.%s-Settings.extension'
        if n == 0:
            return (self.spawn('finder Documents', [op, os.path.expanduser('~/Documents')]) and self.wait(3)
                    and self.spawn('finder Downloads', [op, os.path.expanduser('~/Downloads')]) and self.wait(3))
        if n == 1:
            return (self.spawn('settings Displays', [op, prefs % 'Displays']) and self.wait(4)
                    and self.spawn('settings Wallpaper', [op, prefs % 'Wallpaper']) and self.wait(4)
                    and self.spawn('settings quit', ['/usr/bin/pkill', '-x', 'System Settings']))
        app, secs = ('Calculator', 4) if n == 2 else ('Notes', 5)
        return (self.spawn(app, [op, '-a', app]) and self.wait(secs)
                and self.spawn(app + ' quit', ['/usr/bin/pkill', '-x', app]))

    def e12(self, limit):
        """E12's session.sh, step by step, so that a step can be named and cut."""
        start = last_burst = time.monotonic()
        if not self.home():
            return
        visit = 0
        while time.monotonic() - start < limit:
            t0, i = time.monotonic(), 0
            while time.monotonic() - t0 < 75:
                n = i % len(STEPS)
                # session 0.1 runs exactly one step, then userdriver's usual 4 s pause
                if not self.spawn('step %d %s' % (n, STEPS[n]), [self.tool('userdriver'), 'session', '0.1', str(n), '4']):
                    return
                i += 1
            if not (self.visit(visit % 4) and self.home()):
                return
            if time.monotonic() - last_burst >= 300:
                if not (self.burst() and self.home()):
                    return
                last_burst = time.monotonic()
            visit += 1

    def after_stop(self, hands_off=60, after=30):
        by_raf = self.det.tripped
        marks = self.obs.marks
        self.event('INPUT STOPPED (%s): take two photos; %d s hands off' % ('rAF' if by_raf else 'observer', hands_off))
        self.alert()
        self.wait(hands_off, stoppable=False)
        # without a rAF stall only the observer knows: a second Shift hold says "recovered"
        still = self.det.stalled if by_raf else self.obs.marks == marks
        if still:
            self.event('still stalled: one wintest')
            self.burst(stoppable=False)
            self.wait(after, stoppable=False)
        self.event('END after stop: rAF stalled=%s, observer marks=%d; page left open' % (self.det.stalled, self.obs.marks))

    def alert(self):
        for _ in range(3):
            subprocess.call(['/usr/bin/afplay', '/System/Library/Sounds/Glass.aiff'])


def main(argv):
    if len(argv) != 3 or argv[2] not in ('dry', 'run'):
        print(__doc__)
        return 64
    rundir, mode = os.path.abspath(argv[1]), argv[2]
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))
    lab = Lab(rundir)
    with open(os.path.join(HERE, 'b53.html'), 'rb') as f:
        server = make_server(f.read(), lab.on_beacon)
    try:
        lab.event('%s start' % mode)
        subprocess.check_call(['/usr/bin/open', '-a', 'Safari', 'http://localhost:%d/b53.html?run=%d' % (PORT, time.time())])
        end = time.monotonic() + 20
        while not lab.det.advanced and time.monotonic() < end:
            lab.wait(0.25, stoppable=False)
        if not lab.det.advanced:
            lab.event('ABORT: no beacon with an advancing rAF counter in 20 s')
            return 3
        if mode == 'dry':
            lab.wait(20, stoppable=False)
            lab.event('END dry: advanced=%s stalled=%s visibility=%s' % (lab.det.advanced, lab.det.stalled, lab.det.vis))
            return 0
        lab.spawn('fit Safari', [lab.tool('userdriver'), 'fit', 'Safari'])
        lab.event('idle 120 s')
        if lab.wait(120):
            lab.event('E12 steps begin')
            lab.e12(20 * 60)
        if lab.stop_wanted():
            lab.after_stop()
        else:
            lab.event('END: no stall seen')
        return 0
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    sys.exit(main(sys.argv))
