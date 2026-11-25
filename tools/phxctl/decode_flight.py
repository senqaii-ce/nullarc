#!/usr/bin/env python3
"""Decode preserved RX16 v1/v2 flight records without accessing the GPU."""
import argparse
import json
from pathlib import Path
import struct

MAGIC = 0x31544c4636315852
PROGRESS_MAGIC = 0x474f525036325850   # meta[6] from b62: progress block and submit fences
BRINGUP_EVENTS = ['?', 'open', 'close', 'submit', 'kill', 'vmfault', 'power', 'adopt',
                  'smu', 'bind', 'hang', 'wdt', 'cc6', 'KTEXT', 'DMA_STOP', 'CTX_HOLD', 'CTX_RECLAIM',
                  'vmfault_owner', 'vmfault_walk_a', 'vmfault_walk_b', 'fence_reject',
                  'fault_regs_lost',   # orch-109: a = default lo, b = default hi, c = CNTL of the lost setup
                  'late_write',        # orch-115: a = owner pid, b = first changed offset, c = value << 32 | handle
                  'late_write_size']   # orch-116: a = BO handle, b = size, c = ns held before the change was seen
FENCE_QUEUES = ('compute', 'gfx')
FENCE_READERS = ('submit', 'retire', 'hangCheck')   # PhxBringup.cpp FenceReader
# phxflight.h: kEvPower 1, kEvFbEvent 2, kEvIopFail 3, kEvResume 4, kEvAliasMap 5, kEvIopSrc 6
ACCEL_EVENTS = [None, 'power', 'fb_event', 'iop_fail', 'resume', 'alias_map', 'iop_src']
FAULT_STATES = {0: 'no client', 1: 'live mapping', 2: 'dropped mapping (held)', 3: 'mapping of a freed BO',
                4: 'unmapped', 5: 'mappings busy'}

def decode(data):
    if len(data) != 1048576:
        raise ValueError('expected exactly 1 MiB')
    magic, version, boot, wall, hb, beats, count = struct.unpack_from('<QIIQQQQ', data)
    if magic != MAGIC or version not in (1, 2):
        raise ValueError('no supported flight record in this snapshot')
    meta = struct.unpack_from('<8Q', data, 0x80)
    yield {'kind': 'header', 'version': version, 'boot_sequence': boot, 'init_wall_seconds': wall,
           'heartbeat_ns': hb, 'beats': beats, 'events_reserved': count,
           'v2_init_ns': meta[0] if version == 2 else None,
           'v2_epoch_us': meta[1] if version == 2 else None,
           'slot_drops': meta[2] if version == 2 else None,
           'event_drops': meta[3] if version == 2 else None,
           'accel_slot_drops': meta[4] if version == 2 else None,
           'accel_event_drops': meta[5] if version == 2 else None}
    accel_hb, accel_beats, accel_count = struct.unpack_from('<3Q', data, 0x40)
    yield {'kind': 'accel_heartbeat', 'ns': accel_hb, 'beats': accel_beats, 'events_reserved': accel_count}
    alive, state = struct.unpack_from('<2Q', data, 0x60)
    yield {'kind': 'watchdog', 'last_alive_ns': alive, 'state': state}
    progress = version == 2 and meta[6] == PROGRESS_MAGIC
    if progress:
        ns, emitted, compute_done, gfx_done, updates = struct.unpack_from('<5Q', data, 0xC0)
        yield {'kind': 'gpu_progress', 'ns': ns, 'emitted': emitted, 'compute_fence_done': compute_done,
               'gfx_fence_done': gfx_done, 'updates': updates}
    for name, slots, events, commits, capacity, total in [
        ('bringup', 0x100, 0x900, 0x70000, 4096, count),
        ('accel', 0x40000, 0x50000, 0x80000, 2048, accel_count),
    ]:
        for slot in range(64):
            what, state, start, done, thread = struct.unpack_from('<IIQQQ', data, slots + slot*32)
            if state:
                yield {'kind': 'active_slot', 'writer': name, 'cpu_at_entry': slot, 'what': what,
                       'state': state, 'operation': ({1: 'rreg', 2: 'wreg', 3: 'smu', 4: 'bar0_read', 5: 'bar0_write', 6: 'bar2_doorbell'}.get(state, 'unknown') if name == 'bringup' else 'accel_scope'),
                       'start_ns': start, 'completed': done, 'thread': hex(thread),
                       'ownership_checked': version == 2}
        for sequence in range(max(0, total-capacity), total):
            index = sequence % capacity
            committed = struct.unpack_from('<Q', data, commits + index*8)[0] == sequence+1 if version == 2 else None
            if committed is False:
                yield {'kind': 'incomplete_event', 'writer': name, 'sequence': sequence}
                continue
            ns, cpu, kind, a, b, c = struct.unpack_from('<QHHIQQ', data, events + index*32)
            epoch_us = meta[1] + (ns-meta[0])//1000 if version == 2 and meta[0] else None
            event = {'kind': 'event', 'writer': name, 'sequence': sequence, 'committed': committed,
                     'type_name': (BRINGUP_EVENTS[kind] if name == 'bringup' and kind < len(BRINGUP_EVENTS)
                                   else 'unknown' if name == 'bringup'
                                   else ACCEL_EVENTS[kind] if kind < len(ACCEL_EVENTS) and ACCEL_EVENTS[kind] else 'accel_event'),
                     'ns': ns, 'estimated_epoch_us': epoch_us, 'cpu': cpu, 'type': kind, 'a': a, 'b': b, 'c': c}
            if name == 'accel' and kind == 6:   # B-47: the source a copied frame read (phxflight.h kEvIopSrc)
                event.update(surface_id=hex(a), generation=b >> 8, source={1: 'new', 2: 'cached'}.get(b & 0xff, 'unknown'),
                             busy_evictions=c)
            if progress and name == 'bringup' and kind == 3:   # submit: c = queue's completed fence << 1 | gfx
                event['fence_done'], event['gfx'] = c >> 1, c & 1
            if name == 'bringup' and kind in (18, 19):   # B-54: table entries for the faulting VA
                base = 0 if kind == 18 else 2
                event.update(levels=a & 0xff, into_page_tables=bool(a & 0x100),
                             **{f'entry{base}': hex(b), f'entry{base + 1}': hex(c)})
            if name == 'bringup' and kind == 20:   # B-54: a refused queue fence reading
                queue, reader = a & 0xff, a >> 8
                event.update(queue=FENCE_QUEUES[queue] if queue < len(FENCE_QUEUES) else 'unknown',
                             reader=FENCE_READERS[reader] if reader < len(FENCE_READERS) else 'unknown',
                             fence_read=b, fence_kept=c)
            if name == 'bringup' and kind == 17:   # b63: the owner of the vmfault just before it
                event.update(pid=a, last_submit=b & 0xffffffff, retired=b >> 32,
                             state=FAULT_STATES.get(c & 0xff, 'unknown'), bo=(c >> 8) & 0xffff, held_to=c >> 24)
            yield event

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    for record in decode(args.snapshot.read_bytes()):
        print(json.dumps(record))
