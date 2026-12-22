"""The landing's lock files in /run/lock, where any user can leave a file at their names.

The planted files are read in a child process, so a read that blocks fails on the timeout
rather than hanging the run.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_lock_files.py
"""

import os
import subprocess
import sys
from pathlib import Path

from deploy_tools.land_lib import turn

_PLANTED = """import os, sys
from deploy_tools.land_lib import pr_lock, serial_lock
from lib import flock
here = sys.argv[1]
def raises(call):
    try:
        call()
    except OSError:
        return "raises"
    return "returns"
os.mkfifo(f"{here}/turn.lock")
os.mkfifo(f"{here}/holder")
open(f"{here}/elsewhere", "w").close()
os.symlink(f"{here}/elsewhere", f"{here}/pr.lock")
serial = flock.lock_file(f"{here}/serial")
print(flock.lock_file(f"{here}/turn.lock") is not None)
print(raises(lambda: serial_lock.note_holder(f"{here}/holder", "7")))
print(repr(serial_lock.holder(f"{here}/serial", f"{here}/holder", f"{here}/{{pr}}")))
print(raises(lambda: pr_lock._lock(f"{here}/pr.lock")))
"""


def test_a_fifo_or_a_link_at_a_lock_files_name_neither_blocks_nor_is_followed(
    tmp_path,
):
    scripts = Path(turn.__file__).resolve().parents[2]
    done = subprocess.run(
        [sys.executable, "-c", _PLANTED, str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(scripts)},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert done.stdout.split() == ["True", "raises", "''", "raises"]
