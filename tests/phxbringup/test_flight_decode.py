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

if __name__=='__main__':unittest.main()
