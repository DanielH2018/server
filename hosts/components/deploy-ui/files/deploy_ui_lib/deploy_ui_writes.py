"""Guards and writes for the deploy UI. A guard returns None to allow, else the refusal text.

`land.sh` meets `DEPLOY_HOLD` on its own: it refuses a forward-only pin bump before the merge,
and any other landing merges and ends `promote-held`. So no guard here reads the hold.
"""

import os
import signal
import subprocess
import sys
from collections.abc import Mapping


REQUIRED_HEADER = "X-Deploy-UI"


def write_allowed(headers: Mapping[str, str]) -> str | None:
    """Refuse a write request missing the CSRF-style header or a JSON body."""
    h = {k.lower(): v for k, v in headers.items()}
    if h.get(REQUIRED_HEADER.lower()) != "1":
        return f"missing {REQUIRED_HEADER}: 1 header"
    if not h.get("content-type", "").startswith("application/json"):
        return "body must be application/json"
    return None


def guard_cancel(pid: int, listed: set[int]) -> str | None:
    """Refuse to cancel a pid the in-flight panel didn't list."""
    if pid not in listed:
        return f"pid {pid} is not a listed landing"
    return None


def terminate(pid: int) -> None:
    """SIGTERM the children first, then the pid.

    Not killpg: a landing started from a shell shares that shell's group, and killing the
    group takes the operator's session.
    """
    kids = subprocess.run(
        ["pgrep", "-P", str(pid)],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    ).stdout.split()
    for k in kids + [str(pid)]:
        try:
            os.kill(int(k), signal.SIGTERM)
        except ProcessLookupError:
            pass


def audit(line: str) -> None:
    """Write one logfmt line to stderr, which the unit's journal keeps as `deploy-ui`.

    Alloy ships it to Loki beside the Landings board.
    """
    print(line, file=sys.stderr, flush=True)
