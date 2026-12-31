"""Where the landing locks live: their host, their directory and a PR lock's file name.

`turn.py`, `slots.py`, `pr_lock.py` and `line.py` place their files by these names.
"""

import inspect
import os
import shlex
from pathlib import Path

from lib.flock import holder_pid
from lib.inventory_lists import LANDING_HOST

LOCK_DIR = Path("/run/lock")
# Moves the locks into another directory, so a test never takes the real ones.
TURN_DIR_ENV = "LAND_TURN_DIR"


def lock_dir() -> Path:
    """The directory of the landing locks: `LOCK_DIR`, or the one `TURN_DIR_ENV` names."""
    return Path(os.environ.get(TURN_DIR_ENV) or LOCK_DIR)


def lock_name(pr: str) -> str:
    """The file name of the lock one landing of PR number `pr` holds (`pr_lock.py`)."""
    return f"homelab-land-pr-{pr}.lock"


def is_landing_host(hostname: str) -> bool:
    """Whether `hostname`, qualified or not, names the host every landing runs on."""
    return hostname.split(".")[0] == LANDING_HOST


_PROBE = f"""import os, sys
{inspect.getsource(holder_pid)}
print("free" if holder_pid(sys.argv[1]) is None else "held")
"""


def probe_command(path: str) -> str:
    """The shell command that prints `held` or `free` for the lock file `path` on its host."""
    return shlex.join(["python3", "-c", _PROBE, path])
