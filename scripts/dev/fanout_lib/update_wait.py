"""The wait that keeps a batch from starting `claude` while the weekly update replaces it.

`hosts/components/claude-code/templates/claude-update.sh.j2` moves the `claude` launcher, and moves it
back when the version it installed does not start. It holds an exclusive `flock` on
`UPDATE_LOCK` from before the move until the launcher is final. A session started in between
could run a version the update is about to take back.

DECIDED: the start waits for the lock and does not hold it, because the lock would last as long
as the session. An update that begins just after the wait still gives the start time to finish.
"""

import sys
from collections.abc import Callable
from pathlib import Path

from lib.flock import holder_pid

# Relative to the home of the user who runs both the update and the batch.
UPDATE_LOCK = ".local/state/claude-update.lock"
# The 5 minutes one update run may take, and slack. The script frees the lock before a second.
WAIT_S = 330.0
POLL_S = 1.0


def wait_for_update(sleep: Callable[[float], None]) -> None:
    """Return once no Claude Code update runs for this user, or after `WAIT_S`."""
    lock = str(Path.home() / UPDATE_LOCK)
    waited = 0.0
    while holder_pid(lock) is not None:
        if waited >= WAIT_S:
            print(
                f"claude-update still holds {lock} after {WAIT_S:.0f}s; starting anyway",
                file=sys.stderr,
            )
            return
        sleep(POLL_S)
        waited += POLL_S
