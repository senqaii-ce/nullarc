#!/usr/bin/env python3
"""Compares the instruction bytes saved in crash reports with the same shared-cache offsets in this (clean) process.
Read-only. usage: textcheck.py [-v] REPORT.ips ..."""
import ctypes as C
import json
import sys
import uuid

lib = C.CDLL(None)
lib._dyld_get_shared_cache_range.restype = C.c_void_p
lib._dyld_get_shared_cache_range.argtypes = [C.POINTER(C.c_size_t)]
size = C.c_size_t()
BASE = lib._dyld_get_shared_cache_range(C.byref(size))
u = (C.c_uint8 * 16)()
lib._dyld_get_shared_cache_uuid(u)
UUID = str(uuid.UUID(bytes=bytes(u)))
task = C.c_uint32.in_dll(lib, 'mach_task_self_').value
lib.mach_vm_read_overwrite.argtypes = [C.c_uint32, C.c_uint64, C.c_uint64, C.c_uint64, C.POINTER(C.c_uint64)]


def clean(addr, n):
    buf = C.create_string_buffer(n)
    got = C.c_uint64()
    r = lib.mach_vm_read_overwrite(task, addr, n, C.addressof(buf), C.byref(got))
    return buf.raw if r == 0 and got.value == n else None


verbose = '-v' in sys.argv
for path in [a for a in sys.argv[1:] if a != '-v']:
    name = path.rsplit('/', 1)[-1]
    try:
        d = json.loads(open(path).read().split('\n', 1)[1])
        t = d['threads'][d['faultingThread']]
        s = t['instructionState']['instructionStream']
        rip = t['threadState']['rip']['value']
        cache = d['sharedCache']
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        print('SKIP  %s' % name)
        continue
    off = rip - s['offset'] - cache['base']
    if cache['uuid'].lower() != UUID:
        print('OTHER-CACHE %s' % name)
        continue
    if not 0 <= off < cache['size']:
        print('NOT-IN-CACHE %s' % name)
        continue
    seen = bytes(s['bytes'])
    good = clean(BASE + off, len(seen))
    if good is None:
        print('UNREADABLE %s' % name)
        continue
    bad = [i for i in range(len(seen)) if seen[i] != good[i]]
    print('%s %s cacheoff %#x rip-off %d: %d of %d bytes differ' % ('CORRUPT' if bad else 'same ', name, off, s['offset'], len(bad), len(seen)))
    if bad and verbose:
        for i in bad:
            print('   cache+%#x page+%#05x mod8=%d %02x -> %02x xor=%02x %s' % (off + i, (off + i) & 0xfff, (off + i) & 7, good[i], seen[i], good[i] ^ seen[i], '<-rip' if i == s['offset'] else ''))
