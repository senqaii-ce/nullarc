#!/usr/bin/env python3
"""orch-131: tools/phxctl/kinst.sh with a fake kmutil in a temporary tree. The Aux KC is published only when kmutil
create succeeds, both inspections of the new collection exit 0 (not only print the right lines), every wanted bundle is
in it, PHXACCEL_UUID matches and the old collection is backed up byte for byte; otherwise the live collection stays
byte-identical and the candidate is removed."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
KINST = ROOT / 'tools/phxctl/kinst.sh'
UUID = 'B19F054D-FFCC-35D3-AD88-2C90090A4F49'
KMUTIL = r'''#!/bin/bash
if [ "$1" = create ]; then
  [ -n "${FAKE_CREATE_FAIL:-}" ] && exit 1
  for ((i = 1; i <= $#; i++)); do [ "${!i}" = -A ] && { j=$((i + 1)); printf 'new collection %s' "${FAKE_NEW_UUID:-x}" > "${!j}"; }; done
  exit 0
fi
if [ "$1" = inspect ]; then
  for ((i = 1; i <= $#; i++)); do [ "${!i}" = -A ] && { j=$((i + 1)); KC=${!j}; }; done
  [ -f "$KC" ] || exit 1
  u=$(sed 's/new collection //' "$KC")
  case " $* " in
    *" --show-kext-uuids "*) printf 'com.luuumi.PhxAccel\t0.1\t/Library/Extensions/PhxAccel.kext\t(%s)\n' "$u"; exit "${FAKE_UUIDS_RC:-0}" ;;
    *) printf 'com.luuumi.PhxAccel\t0.1\n'; exit "${FAKE_LIST_RC:-0}" ;;
  esac
fi
exit 2
'''


class KinstTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.bin, self.le, self.bk = t / 'bin', t / 'le', t / 'bk'
        self.bin.mkdir(); (self.le / 'PhxAccel.kext').mkdir(parents=True)
        (self.bin / 'kmutil').write_text(KMUTIL); (self.bin / 'kmutil').chmod(0o755)
        self.kc = t / 'aux.kc'
        self.old = b'old collection D2158575\x00\x01\x02'
        self.kc.write_bytes(self.old)
        self.log = t / 'kmutil.log'

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, **env):
        e = dict(os.environ, PATH=f'{self.bin}:/usr/bin:/bin', PHX_AUX_KC=str(self.kc), PHX_LE_DIR=str(self.le),
                 PHX_KMUTIL_LOG=str(self.log), BK=str(self.bk), PHXACCEL_UUID=UUID, FAKE_NEW_UUID=UUID)
        e.update(env)
        r = subprocess.run(['/bin/bash', str(KINST)], env=e, capture_output=True, text=True)
        self.out = r.stdout + r.stderr
        return r.returncode

    def unchanged(self):
        return self.kc.read_bytes() == self.old and not Path(str(self.kc) + '.phx-new').exists()

    def test_publishes_when_everything_succeeds(self):
        self.assertEqual(self.go(), 0, self.out)
        self.assertEqual(self.kc.read_text(), f'new collection {UUID}')
        backups = list(self.bk.iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.old)

    def test_inspection_printing_right_lines_then_failing_does_not_publish(self):
        for env in (dict(FAKE_LIST_RC='1'), dict(FAKE_UUIDS_RC='1'), dict(FAKE_UUIDS_RC='3')):
            with self.subTest(env=env):
                self.assertEqual(self.go(**env), 1, self.out)
                self.assertTrue(self.unchanged(), self.out)
                self.assertIn('inspect', self.out)

    def test_other_refusals_leave_the_collection(self):
        for env in (dict(FAKE_CREATE_FAIL='1'), dict(FAKE_NEW_UUID='00000000-0000-0000-0000-000000000000')):
            with self.subTest(env=env):
                self.assertEqual(self.go(**env), 1, self.out)
                self.assertTrue(self.unchanged(), self.out)


if __name__ == '__main__':
    r = unittest.main(exit=False, verbosity=0).result
    print('PASS: kinst publication rules' if r.wasSuccessful() else 'FAIL')
    sys.exit(0 if r.wasSuccessful() else 1)
