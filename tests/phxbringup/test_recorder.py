import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('recorder', Path(__file__).resolve().parents[2] / 'tools/phxctl/rx16_karakutu.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class RecorderTests(unittest.TestCase):
    def test_restart_does_not_rewrite_previous_boot(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'text_value', return_value='evidence'), patch.object(m, 'sysctl_bytes', return_value=None):
            root = Path(tmp)
            self.assertTrue(m.save_previous('BOOT', root))
            path = root / 'BOOT/previous.json'
            initial = path.stat().st_mtime_ns
            m.save_previous('BOOT', root)
            self.assertEqual(initial, path.stat().st_mtime_ns)
            with patch.object(m, 'sysctl_bytes', return_value=b'raw-flight-record'):
                m.save_previous('BOOT', root)
            self.assertEqual((root / 'BOOT/flight-prev.bin').read_bytes(), b'raw-flight-record')

    def test_previous_records_carveout_and_header(self):
        """B-71: the record notes where it was read (phx-fb-phys) and whether the header there was valid."""
        cases = [('boot #4 (wall 1795610570): last heartbeat', {'flight_header_valid': True}),
                 ('no flight record from the previous boot (magic 0xa90a2553a54a2557)\n',
                  {'flight_header_valid': False, 'flight_magic': '0xa90a2553a54a2557'})]
        for text, want in cases:
            with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'text_value', return_value=text), \
                    patch.object(m, 'sysctl_bytes', return_value=None), patch.object(m, 'ioreg_number', return_value=13958643712):
                root = Path(tmp)
                self.assertTrue(m.save_previous('BOOT', root))
                record = json.loads((root / 'BOOT/previous.json').read_text())
                self.assertEqual(record['fb_phys'], 13958643712)
                for k, v in want.items():
                    self.assertEqual(record[k], v)
        out = '  |   "phx-fb-phys" = 13958643712\n'
        with patch.object(m.subprocess, 'run', return_value=type('R', (), {'stdout': out})()):
            self.assertEqual(m.ioreg_number('PhxBringup', 'phx-fb-phys'), 13958643712)
        with patch.object(m.subprocess, 'run', side_effect=OSError):
            self.assertIsNone(m.ioreg_number('PhxBringup', 'phx-fb-phys'))

    def test_missing_is_not_zero(self):
        with patch.object(m, 'sysctl_bytes', return_value=None):
            self.assertIsNone(m.counter('phx_dma_unsafe'))
        with patch.object(m, 'sysctl_bytes', return_value=b'\0'*8):
            self.assertEqual(m.counter('phx_dma_unsafe'), 0)

    def test_heartbeat_independent_of_driver_and_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'LOGDIR', Path(tmp)), patch.object(m, 'sysctl_bytes', side_effect=AssertionError), patch.object(m.subprocess, 'run', side_effect=AssertionError):
            m.Recorder('BOOT').heartbeat()
            record = json.loads((Path(tmp) / 'rx16_heartbeat.jsonl').read_text())
            self.assertEqual(record['boot_id'], 'BOOT')
            self.assertGreater(record['monotonic_ns'], 0)
            self.assertIn('T', record['time'])

    def test_fullsync_fallback(self):
        with patch.object(m.fcntl, 'fcntl', side_effect=OSError('unsupported')), patch.object(m.os, 'fsync') as fs:
            m.sync_fd(123)
            fs.assert_called_once_with(123)

    def test_reclaimed_history_is_distinct_from_currently_held_clients(self):
        counters={'phx_mem_quarantined': 0, 'phx_mem_quarantine_total': 2, 'phx_mem_reclaimed': 2}
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, 'LOGDIR', Path(tmp)), patch.object(m, 'counter', side_effect=lambda name: counters.get(name)), patch.object(m, 'text_value', return_value=''):
            m.Recorder('BOOT').telemetry()
            row=json.loads((Path(tmp)/'rx16_telemetry.jsonl').read_text())
            self.assertEqual(row['schema'], 9)
            for key,value in counters.items():self.assertEqual(row['values'][key], value)

if __name__ == '__main__':
    unittest.main()
