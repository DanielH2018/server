#!/usr/bin/env python3
"""Reads the repair's {ts,ok,msg} state file and prints its verdict.

Prints one tab-separated line — `up<TAB>msg` or `down<TAB>msg` — for a wrapper to turn into a
textfile verdict. Always exits 0: a DOWN is data to report, not a crash, and the wrapper needs the
message either way.

Runs on daniel-box via `uv run --no-project --python <pin>` (host_python_version in
estate/vars.yml). Carries no secrets.

Usage: state_push.py <label> <state-file> <max-age-hours>
"""

import json
import os
import sys
import time
from collections.abc import Mapping
from typing import Any


def verdict(
    state: Mapping[str, object], age_s: float, max_age_s: float, label: str
) -> tuple[bool, str]:
    """Pure: (ok, msg) for one state file.

    Order matters. A run that reported failure is reported as that failure even if it is also
    stale, because its own message names the cause and "N hours ago" does not.
    """
    if not state.get("ok"):
        return False, "%s: %s" % (label, state.get("msg", "?"))
    if age_s > max_age_s:
        return False, "last %s %.1fh ago (max %.1fh)" % (
            label,
            age_s / 3600.0,
            max_age_s / 3600.0,
        )
    return True, "%s ok %.1fh ago: %s" % (label, age_s / 3600.0, state.get("msg", ""))


def read_state(
    path: str, now: float | None = None
) -> tuple[dict[str, Any], float] | tuple[None, str]:
    """(state, age_s) or (None, reason). `now` dates the age; None reads the clock.

    A missing or unparseable file is a failure, not a skip — it is indistinguishable from a cron
    that has never run.
    """
    if not os.path.exists(path):
        return None, "no state file at %s (never ran?)" % path
    try:
        with open(path) as fh:
            state = json.load(fh)
    except (OSError, ValueError) as e:
        return None, "unreadable state file %s: %s" % (path, e)
    ts = state.get("ts")
    if not isinstance(ts, (int, float)):
        return None, "state file %s has no usable ts" % path
    return state, (now if now is not None else time.time()) - ts


def main(argv: list[str], now: float | None = None) -> int:
    """Print the `up`/`down`-tab-message line for one state file.

    Args:
        argv: sys.argv — argv[0] is ignored, the rest is label, state file, max age in hours.
        now: the epoch the age is measured from; None reads the clock. A test passes a
            fixed one so a fixture stamped `now` reads as exactly zero seconds old.

    Always returns 0: a malformed call or a DOWN verdict are both printed as data for the
    wrapper to report, never raised.
    """
    args = argv[1:]
    if len(args) != 3:
        print("down\tstate_push.py called with %d args (need 3)" % len(args))
        return 0
    label, path, max_age_h = args
    found = read_state(path, now)
    if found[0] is None:
        print("down\t%s" % found[1])
        return 0
    state, age_s = found
    ok, msg = verdict(state, age_s, float(max_age_h) * 3600, label)
    print("%s\t%s" % ("up" if ok else "down", msg))
    return 0


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    sys.exit(main(sys.argv))
