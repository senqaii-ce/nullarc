#!/usr/bin/env python3
"""Application and system crash watch for the RX16 test runs (read-only).

Reports land in two directories, and a repeat of a known signature may only touch an older file (xattr `Multiple: y`),
so this compares mtime and ctime of both directories and also lists the signal exits runningboardd logged.

  crashwatch.py begin STATE.json     before the run
  crashwatch.py end   STATE.json     after it: changed reports, signal exits, B-57 repeats counted separately
"""
import json
import os
import re
import subprocess
import sys
import time

DIRS = ('/Library/Logs/DiagnosticReports', os.path.expanduser('~/Library/Logs/DiagnosticReports'))
CRASH_SIGNALS = (4, 5, 6, 7, 8, 10, 11)
EXIT = re.compile(r'^(\S+ \S+) .*\[\w+<(.+)>:(\d+)\] termination reported by launchd \(2, (\d+), \d+\)')


def snapshot(dirs=DIRS):
    """Raises OSError when either directory or a report in it cannot be read: that is not "no new report"."""
    files = {}
    for d in dirs:
        for name in os.listdir(d):
            path = os.path.join(d, name)
            try:
                st = os.stat(path)
            except FileNotFoundError:       # retired while we looked
                continue
            if not os.path.isdir(path):
                files[path] = [st.st_mtime, st.st_ctime]
    return files


def changed(before, after):
    return [('updated' if p in before else 'new', p) for p in sorted(after) if after[p] != before.get(p)]


def parse_exits(text):
    out = []
    for line in text.splitlines():
        m = EXIT.match(line)
        if m and int(m.group(4)) in CRASH_SIGNALS:
            out.append({'time': m.group(1), 'what': m.group(2), 'pid': int(m.group(3)), 'signal': int(m.group(4))})
    return out


def known_b57(e):
    return 'com.apple.Notes' in e['what'] and e['signal'] == 4


def report_pid(path):
    try:
        with open(path) as f:
            return json.loads(f.read().split('\n', 1)[1]).get('pid')
    except (OSError, ValueError, IndexError):
        return None


def summary(state):
    start = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(state['time']))
    log = subprocess.run(
        ['/usr/bin/log', 'show', '--start', start, '--style', 'compact', '--predicate',
         'process == "runningboardd" AND eventMessage CONTAINS "termination reported by launchd (2, "'],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if log.returncode:
        return ['crashwatch: log show FAILED, signal exits unknown: %s' % log.stderr.strip()], None
    exits = parse_exits(log.stdout)
    try:
        reports = changed(state['files'], snapshot())
    except OSError as e:
        return ['crashwatch: report directories FAILED, new reports unknown: %s' % e], None
    by_pid = {report_pid(p): os.path.basename(p) for _, p in reports if p.endswith('.ips')}
    lines = ['report %s: %s' % r for r in reports]
    for e in exits:
        lines.append('exit %s %s pid %d signal %d %s report=%s' % (
            e['time'], e['what'], e['pid'], e['signal'], 'B-57' if known_b57(e) else 'OTHER',
            by_pid.get(e['pid'], '-')))
    other = sum(not known_b57(e) for e in exits)
    lines.append('summary since %s: %d changed reports, %d B-57 exits, %d other signal exits'
                 % (start, len(reports), len(exits) - other, other))
    return lines, other


def main(argv):
    if len(argv) != 3 or argv[1] not in ('begin', 'end'):
        print(__doc__)
        return 64
    if argv[1] == 'begin':
        try:
            files = snapshot()
        except OSError as e:
            print('crashwatch: report directories FAILED: %s' % e)
            return 1
        with open(argv[2], 'w') as f:
            json.dump({'time': time.time(), 'files': files}, f)
        return 0
    with open(argv[2]) as f:
        lines, other = summary(json.load(f))
    print('\n'.join(lines))
    return 1 if other is None else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
