import importlib.util
import json
from pathlib import Path
import plistlib
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('postboot', ROOT/'tools/phxctl/rx16_postboot_check.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class PostbootTests(unittest.TestCase):
    def check(self, build=56, raw_size=1048576, unsafe=0, tlb_timeout_us=100000, quarantine_total=0, reclaimed=0):
        opened = False
        def run(*args):
            nonlocal opened
            if args[0].endswith('/mesboot'):
                self.assertEqual(args[1:], ('layout',))
                opened = True
                return b'VRAM MC=0x8000000000 physical=0x340000000 size=0x100000000'
            if args[0].endswith('/ioreg'):
                return plistlib.dumps([{'phx-build': build, 'phx-flight-ready': True, 'phx-tlb-timeout-us': tlb_timeout_us}])
            self.assertTrue(opened, 'BSD counters must not be queried before first diagnostic client')
            values = dict(zip(m.KEYS, [0, 1, 1, 0, 0, unsafe, 0, 0]))
            values.update(phx_mem_quarantine_total=quarantine_total, phx_mem_reclaimed=reclaimed)
            return str(values[args[-1].split('.')[-1]]).encode()
        recorder = Mock()
        recorder.text_value.return_value = 'BOOT'
        recorder.sysctl_bytes.return_value = bytes(raw_size)
        with patch.object(m, 'run', side_effect=run), patch.dict(sys.modules, {'rx16_karakutu': recorder}), patch.object(Path, 'exists', return_value=True), patch.object(m.time, 'sleep'):
            m.main()
        return json.loads(recorder.atomic_evidence.call_args[0][1])

    def test_lazy_counters_initialized_without_gpu_bringup(self):
        result = self.check()
        self.assertTrue(result['passed'])
        self.assertEqual(result['scope'], 'boot_guards_and_logging')

    def test_wrong_build_truncated_raw_or_dma_stop_fail(self):
        for kwargs in ({'build': 54}, {'build': 64}, {'build': 57, 'tlb_timeout_us': 1000}, {'raw_size': 8192}, {'unsafe': 1}):
            self.assertFalse(self.check(**kwargs)['passed'])

    def test_b58_reports_explicit_timeout_policy(self):
        result = self.check(build=58)
        self.assertTrue(result['passed'])
        self.assertEqual(result['tlb_timeout_us'], 100000)

    def test_b59_to_b63_require_fresh_reclamation_counters(self):
        for build in (59, 60, 61, 62, 63):
            result = self.check(build=build)
            self.assertTrue(result['passed'])
            self.assertEqual(result['recovery'], dict.fromkeys(m.RECOVERY_KEYS, 0))
            for changes in ({'quarantine_total': 1}, {'reclaimed': 1}, {'reclaimed': None}):
                self.assertFalse(self.check(build=build, **changes)['passed'])

if __name__ == '__main__':
    unittest.main()
