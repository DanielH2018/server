"""The SessionStart banner's service section: down scrape targets.

The package name is `hooklib`, not `lib`, so it never shares a namespace-package name with
`scripts/lib` (see session-health.py's own import comment).

Every function here takes its subprocess runner as an argument rather than importing one.
That is what lets `session-health.py` keep a `_run` bound to the repo directory while a test
drives these against a table of canned results, without patching a first-party module.
"""

import json
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from lib.json_types import JsonValue

    type Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]


# DECIDED: a copy of monitor-bridge's envelope rule (`bridge/net.py:_query_result`), not an
# import: hooklib imports nothing first-party, and reads probe.py only as a subprocess.
def _active_targets(stdout: str) -> list[dict[str, JsonValue]]:
    """The `data.activeTargets` objects of `probe.py targets --json`.

    An absent `data` or `activeTargets` reads as an empty list.

    Raises:
        ValueError: The output is not JSON, or the answer, its `data` or a target is not an
            object, or `activeTargets` is not a list. A `"data": null` raises.
    """
    body = json.loads(stdout)
    if not isinstance(body, dict):
        raise ValueError(f"the answer is {type(body).__name__}, not an object")
    data = body.get("data", {})
    if not isinstance(data, dict):
        raise ValueError(f"data is {type(data).__name__}, not an object")
    active = data.get("activeTargets", [])
    if not isinstance(active, list) or not all(isinstance(t, dict) for t in active):
        raise ValueError("data.activeTargets is not a list of objects")
    return active


def target_problems(run: Runner) -> list[str]:
    """Return down Prometheus scrape targets.

    Best-effort: returns [] on any failure, since monitoring being unreachable must not
    block or spam session start. A timeout of the probe propagates, so `run_sections`
    names it.

    Args:
        run: `session-health.py`'s `_run` — takes (argv, timeout), raises on timeout or a
            missing binary.
    """
    try:
        res = run(
            [
                "uv",
                "run",
                "python",
                "scripts/diagnostics/probe.py",
                "targets",
                "--json",
            ],
            6,
        )
        active = _active_targets(res.stdout)
    except subprocess.TimeoutExpired:
        raise
    except Exception:
        return []
    bad = []
    for t in active:
        if t.get("health") == "up":
            continue
        labels = t.get("labels", {})
        if not isinstance(labels, dict):
            labels = {}
        job = labels.get("job", "?")
        inst = labels.get("instance", "?")
        last_error = t.get("lastError")
        err = last_error.strip()[:70] if isinstance(last_error, str) else ""
        bad.append(
            "  ✗ target {} [{}] {}".format(job, inst, "— " + err if err else "down")
        )
    return bad
