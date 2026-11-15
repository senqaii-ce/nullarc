import importlib.util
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

if __name__=='__main__':unittest.main()
