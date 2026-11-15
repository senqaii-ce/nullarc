import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('checked', ROOT / 'tools/phxctl/phx_checked.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class BootstrapTests(unittest.TestCase):
    def test_driver_and_firmware_failures(self):
        for cmd, out, bad in [
            (['wreg'], 'kr 0x00000000', False),
            (['wreg'], 'kr 0xe00002bc', True),
            (['raw'], 'kr 0x00000000 status 0x1', True),
            (['smu'], 'kr 0x0 resp 0x01 (OK)', False),
            (['smu'], 'kr 0x0 resp 0xfc (Busy)', True),
            (['loadfw', 'file', '256', '100', '2', '0'], 'loadfw file[0x100:+99] kr 0x0 status 0x0', True),
            (['loadfw', 'file', '256', '100', '2', '0'], 'loadfw file[0x100:+100] kr 0x0 status 0x0', False),
            (['autoload'], 'TIMEOUT', True),
        ]:
            self.assertEqual(m.failed(['phxctl'] + cmd, SimpleNamespace(stdout=out, returncode=0)), bad, out)

    def test_full_stops_before_next_hardware_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'phxctl').mkdir()
            # Production full.sh, with fake hardware commands; no privilege escalation.
            (root / 'bringup5.sh').write_text('#!/bin/bash\nexit "${BRINGUP_RC:-0}"\n')
            tool = root / 'phxctl/mesboot'
            tool.write_text('#!/bin/bash\necho "$1" >> "$TEST_CALLS"\n[[ "$1" != "$FAIL_STEP" ]]\n')
            tool.chmod(0o755)
            phx = root / 'phxctl/phxctl'
            phx.write_text('#!/bin/bash\necho "wreg kr 0x0"\n'); phx.chmod(0o755)
            shutil.copy(ROOT/'tools/phxctl/phx_checked.py', root/'phxctl/phx_checked.py')
            # Fake id reports root: test never needs sudo or any real driver access.
            (root/'id').write_text('#!/bin/bash\necho 0\n'); (root/'id').chmod(0o755)
            for fail, expected in [('gart', ['gart']), ('mes', ['gart','mes']), ('kiqsched', ['gart','mes','kiqsched']), ('none', ['gart','mes','kiqsched'])]:
                calls = root/'calls'; calls.unlink(missing_ok=True)
                env = {**os.environ, 'PATH': str(root)+':/usr/bin:/bin', 'PHX_GPU_DIR': str(root), 'TEST_CALLS': str(calls), 'FAIL_STEP': fail}
                r = subprocess.run(['/bin/bash', str(ROOT/'tools/phxctl/full.sh'), 'kiqsched'], env=env, capture_output=True)
                self.assertEqual(calls.read_text().splitlines(), expected)
                self.assertEqual(r.returncode == 0, fail == 'none')
            calls.unlink()
            r = subprocess.run(['/bin/bash', str(ROOT/'tools/phxctl/full.sh'), 'kiqsched'], env={**env, 'BRINGUP_RC': '1'}, capture_output=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(calls.exists())

if __name__ == '__main__':
    unittest.main()
