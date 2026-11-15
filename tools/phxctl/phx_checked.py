#!/usr/bin/env python3
"""Propagate phxctl's printed IOKit/PSP/SMU failures to shell callers."""
import re
import subprocess
import sys

def failed(command, result):
    out = result.stdout
    if result.returncode or re.search(r'\b(err|error|TIMEOUT|failed)\b', out, re.I):
        return True
    if any(int(x, 16) for x in re.findall(r'\b(?:kr|status)\s+(0x[0-9a-fA-F]+)', out)):
        return True
    if command[1] == 'smu' and 'resp 0x01 (OK)' not in out:
        return True
    if command[1] in ('stage', 'loadfw'):
        match = re.search(r'\[0x[0-9a-fA-F]+:\+(\d+)\]', out)
        if not match or int(match[1]) != int(command[4], 0):
            return True
    return False

def main():
    command = sys.argv[1:]
    if len(command) < 2:
        return 2
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        print((exc.stdout or b'').decode(errors='replace'), end='')
        print('phxctl timed out; bring-up stopped', file=sys.stderr)
        return 1
    print(result.stdout, end='', flush=True)
    return int(failed(command, result))

if __name__ == '__main__':
    sys.exit(main())
