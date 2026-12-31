"""Where the landing locks live: their host, their directory and a PR lock's file name.

`turn.py`, `slots.py`, `pr_lock.py` and `line.py` place their files by these names.
"""

import inspect
import shlex
from pathlib import Path

from lib.flock import holder_pid

LOCK_DIR = Path("/run/lock")
# The host whose files are the landing locks. The lander units run there.
TURN_HOST = "daniel-box"
# Moves the locks into a directory on this host, so a test never takes the real ones.
TURN_DIR_ENV = "LAND_TURN_DIR"


def lock_name(pr: str) -> str:
    """The file name of the lock one landing of PR number `pr` holds (`pr_lock.py`)."""
    return f"homelab-land-pr-{pr}.lock"


def is_turn_host(hostname: str) -> bool:
    """Whether `hostname`, qualified or not, names the host that keeps the turn."""
    return hostname.split(".")[0] == TURN_HOST


_PROBE = f"""import os, sys
{inspect.getsource(holder_pid)}
print("free" if holder_pid(sys.argv[1]) is None else "held")
"""


def probe_command(path: str) -> str:
    """The shell command that prints `held` or `free` for the lock file `path` on its host."""
    return shlex.join(["python3", "-c", _PROBE, path])
