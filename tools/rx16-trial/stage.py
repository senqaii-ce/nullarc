"""Render the accepted upstream bringup5.sh with the trial's fixed paths."""
from pathlib import Path
import subprocess
import sys

from trial import BASE, CANDIDATE, STATE

if len(sys.argv) != 2:
    sys.exit("usage: python3 stage.py STAGING_DIRECTORY")
stage = Path(sys.argv[1])
source = subprocess.check_output(["git", "show", f"{CANDIDATE}:tools/phxctl/bringup5.sh"], text=True)
if "~/gpu/fwaddr.log" not in source or "~/gpu/phxctl/phxctl" not in source:
    sys.exit("candidate bringup5.sh does not match the reviewed path layout")
source = source.replace("~/gpu/fwaddr.log", str(STATE / "fwaddr.log")).replace("~/gpu/", str(BASE) + "/")
if "~/gpu" in source:
    sys.exit("home-relative GPU path in rendered script")
(stage / "bringup5.sh").write_text(source)
