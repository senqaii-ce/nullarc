import importlib.util
import re
from pathlib import Path
import struct
import unittest

spec=importlib.util.spec_from_file_location('decoder', Path(__file__).resolve().parents[2]/'tools/phxctl/decode_flight.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class FlightDecodeTests(unittest.TestCase):
    def test_partial_event_never_presented_as_complete(self):
        data=bytearray(1048576)
        struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,2,3,100,30,2,2)
        struct.pack_into('<2Q',data,0x80,1000000000,100000000)
        struct.pack_into('<QHHIQQ',data,0x900,2000000000,1,14,5,6,7)
        struct.pack_into('<Q',data,0x70000,1)
        rows=list(m.decode(data));events=[r for r in rows if r['kind']=='event']
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]['estimated_epoch_us'],101000000)
        self.assertEqual(events[0]['type'],14)
        self.assertTrue(any(r['kind']=='incomplete_event' and r['sequence']==1 for r in rows))
        struct.pack_into('<I',data,8,1)
        events=[r for r in m.decode(data) if r['kind']=='event']
        self.assertEqual(len(events),2)
        self.assertTrue(all(r['committed'] is None for r in events))

    def test_invalid_snapshot(self):
        for data in (b'', bytes(1048576)):
            with self.assertRaises(ValueError):list(m.decode(data))

    def test_hold_and_reclaim_events_are_named_without_guessing_unknown_types(self):
        data=bytearray(1048576)
        struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,2,3,100,30,2,3)
        for i,kind in enumerate((15,16,65535)):
            struct.pack_into('<QHHIQQ',data,0x900+i*32,100,1,kind,7,99,1234)
            struct.pack_into('<Q',data,0x70000+i*8,i+1)
        events=[r for r in m.decode(data) if r['kind']=='event']
        self.assertEqual([r['type_name'] for r in events], ['CTX_HOLD','CTX_RECLAIM','unknown'])
        self.assertTrue(all(r['committed'] and r['a']==7 and r['b']==99 for r in events))

    def test_bar_scopes_keep_byte_offset_and_writer_identity(self):
        data=bytearray(1048576)
        struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,2,3,100,30,2,0)
        for cpu,state in enumerate((4,5,6)):
            struct.pack_into('<IIQQQ',data,0x100+cpu*32,0x24000,state,123,4,0x5678)
        struct.pack_into('<IIQQQ',data,0x40000,0x204,4,123,4,0x5678)
        rows=[r for r in m.decode(data) if r['kind']=='active_slot']
        self.assertEqual([r['operation'] for r in rows], ['bar0_read','bar0_write','bar2_doorbell','accel_scope'])
        self.assertTrue(all(r['what']==0x24000 and r['ownership_checked'] for r in rows[:3]))

    def test_b62_progress_and_submit_fences(self):
        data=bytearray(1048576)
        struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,2,3,100,30,2,1)
        struct.pack_into('<8Q',data,0x80,1000,2000,0,0,0,0,m.PROGRESS_MAGIC,0)
        struct.pack_into('<5Q',data,0xC0,5000,90,80,88,12)
        struct.pack_into('<QHHIQQ',data,0x900,4000,2,3,1,90,(88<<1)|1)
        struct.pack_into('<Q',data,0x70000,1)
        rows=list(m.decode(data))
        progress=[r for r in rows if r['kind']=='gpu_progress']
        self.assertEqual(progress,[{'kind':'gpu_progress','ns':5000,'emitted':90,'compute_fence_done':80,
                                    'gfx_fence_done':88,'updates':12}])
        submit=[r for r in rows if r['kind']=='event'][0]
        self.assertEqual((submit['fence_done'],submit['gfx']),(88,1))
        # without the marker (b61 and older) c stays the plain gfx flag and no progress is invented
        struct.pack_into('<Q',data,0x80+6*8,0)
        rows=list(m.decode(data))
        self.assertFalse(any(r['kind']=='gpu_progress' for r in rows))
        self.assertNotIn('fence_done',[r for r in rows if r['kind']=='event'][0])

    def test_fence_reject_keeps_both_64_bit_values(self):
        source=(Path(__file__).resolve().parents[2]/'src/phxbringup/PhxBringup.cpp').read_text()
        names=re.search(r'enum \{ kFltEvClientOpen = 1,(.*?)\};',source,re.S).group(1).replace('\n',' ').split(',')
        hang=[n.strip() for n in names].index('kFltEvHang')+2
        kind=hang+int(re.search(r'kFltEvFenceReject = kFltEvHang \+ (\d+);',source).group(1))
        self.assertEqual(m.BRINGUP_EVENTS[kind],'fence_reject')
        readers=re.search(r'enum FenceReader : uint32_t \{(.*?)\};',source).group(1)
        self.assertEqual([n.lower() for n in re.findall(r'kFence(\w+) =',readers)],[n.lower() for n in m.FENCE_READERS])
        data=bytearray(1048576)
        cases=[(q,r,2**64-1-r,(5<<32)+q) for q in (0,1) for r in (0,1,2)]+[(7,9,1,2)]
        struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,2,3,100,30,2,len(cases))
        for i,(q,r,raw,kept) in enumerate(cases):
            struct.pack_into('<QHHIQQ',data,0x900+i*32,100,1,kind,q|(r<<8),raw,kept)
            struct.pack_into('<Q',data,0x70000+i*8,i+1)
        events=[r for r in m.decode(data) if r['kind']=='event']
        self.assertEqual([(e['type_name'],e['queue'],e['reader'],e['fence_read'],e['fence_kept']) for e in events],
                         [('fence_reject',q,r,raw,kept) for (q,r),(_,_,raw,kept) in
                          zip([(q,r) for q in ('compute','gfx') for r in ('submit','retire','hangCheck')]+[('unknown','unknown')],cases)])

    def test_older_records_decode_as_before(self):
        # every older type, in both format versions: names and fields unchanged, no fence_reject fields
        old=['?','open','close','submit','kill','vmfault','power','adopt','smu','bind','hang','wdt','cc6','KTEXT',
             'DMA_STOP','CTX_HOLD','CTX_RECLAIM','vmfault_owner','vmfault_walk_a','vmfault_walk_b']
        for version in (1,2):
            data=bytearray(1048576)
            struct.pack_into('<QIIQQQQ',data,0,m.MAGIC,version,3,100,30,2,len(old))
            for kind in range(len(old)):
                struct.pack_into('<QHHIQQ',data,0x900+kind*32,100,1,kind,0x101,7,8)
                struct.pack_into('<Q',data,0x70000+kind*8,kind+1)
            events=[r for r in m.decode(data) if r['kind']=='event']
            self.assertEqual([e['type_name'] for e in events],old)
            self.assertFalse(any('fence_read' in e or 'reader' in e or 'queue' in e for e in events))

if __name__=='__main__':unittest.main()
