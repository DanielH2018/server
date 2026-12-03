"""The SessionStart banner's service section: down scrape targets.

Split out of session-health.py, which sat at exactly its 600-line cap with no headroom
(tests/_ratchet.py), the same reason `worktree_lines` was split before it. Package
name is `hooklib`, not `lib`, so it never shares a namespace-package name with `scripts/lib`
(see session-health.py's own import comment).

Every function here takes its subprocess runner as an argument rather than importing one.
That is what lets `session-health.py` keep a `_run` bound to the repo directory while a test
drives these against a table of canned results, without patching a first-party module.
"""

import json
import os
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from lib.json_types import JsonValue

    type Runner = Callable[[list[str], int], subprocess.CompletedProcess[str]]


def k8s_namespace(repo: str) -> str | None:
    """Return k8s_namespace from the plaintext vars file probe.py reads it from.

    Duplicated rather than imported — `target_problems` shells out to probe.py rather than
    importing it (see its own docstring), and this stays consistent with that.
    """
    path = os.path.join(repo, "k8s", "vars.yml")
    try:
        with open(path) as f:
            for line in f:
                if line.startswith("k8s_namespace:"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        return None
    return None


def is_scaled_to_zero(run: Runner, job: str, namespace: str | None) -> bool:
    """True only if `job`'s backing Deployment is confirmed to have `spec.replicas: 0`.

    That is an on-demand game server (terraria-stats, valheim-stats) deliberately left idle,
    not a failure. Any lookup failure (wrong kind, missing Deployment, kubectl error,
    timeout) returns False: a down target we can't explain to be intentional stays reported
    rather than silently swallowed.
    """
    if not namespace:
        return False
    try:
        res = run(
            [
                "k3s",
                "kubectl",
                "-n",
                namespace,
                "get",
                "deployment",
                job,
                "-o",
                "jsonpath={.spec.replicas}",
            ],
            5,
        )
    except subprocess.TimeoutExpired, OSError:
        return False
    if res.returncode != 0:
        return False
    try:
        return int(res.stdout.strip()) == 0
    except ValueError:
        return False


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


def target_problems(
    run: Runner,
    repo: str,
    namespace: str | None = None,
    scaled_to_zero: Callable[[Runner, str, str | None], bool] = is_scaled_to_zero,
) -> list[str]:
    """Return down Prometheus scrape targets, minus any deliberately scaled to 0 replicas.

    Best-effort: returns [] on any failure, since monitoring being unreachable must not
    block or spam session start. A timeout of the probe propagates, so `run_sections`
    names it.

    Args:
        run: `session-health.py`'s `_run` — takes (argv, timeout), raises on timeout or a
            missing binary.
        repo: the checkout to read `k8s_namespace` from.
        namespace: the namespace to ask about, read from `repo` when not given.
        scaled_to_zero: `is_scaled_to_zero`-shaped — a seam, so a test can decide which job
            is intentionally idle without a live cluster.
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
    if namespace is None:
        namespace = k8s_namespace(repo)
    bad = []
    for t in active:
        if t.get("health") == "up":
            continue
        labels = t.get("labels", {})
        if not isinstance(labels, dict):
            labels = {}
        job = labels.get("job", "?")
        if not isinstance(job, str):
            job = "?"
        if scaled_to_zero(run, job, namespace):
            continue
        inst = labels.get("instance", "?")
        last_error = t.get("lastError")
        err = last_error.strip()[:70] if isinstance(last_error, str) else ""
        bad.append(
            "  ✗ target {} [{}] {}".format(job, inst, "— " + err if err else "down")
        )
    return bad
