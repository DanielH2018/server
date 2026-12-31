"""The health gate a landing ends with: `probe.py health` for every tag a promotion applied.

Each tag's state is `ok`, `unhealthy`, `rolling` (a rollout has not finished, and nothing else is
wrong), `unreadable` (the probe could not read its store) or `skipped` (the tag declares no
workload), and `gate` folds them into one verdict.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_health_gate.py
"""

import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple


from lib.repo_paths import REPO
from lib.summary import grouped
from diagnostics.probe_lib.health_checkout import STALE_CHECKOUT
from lib.exit_codes import PROBE_NOT_APPLICABLE, PROBE_ROLLING, PROBE_UNREADABLE
from lib import failing_inputs, snapshot_uv

# Floor set by the alert plane: up to 90s for a fresh probe sample, a 60s re-read, and a second
# probe wait, plus render and kubectl reads.
PROBE_TIMEOUT_S = 300
# Every probe spends the one request allowance Traefik gives this host, and three at a time stay
# under it on all but the broadest landings.
PROBES_AT_ONCE = 3


@dataclass(frozen=True)
class GateTools:
    """The boundary the health gate crosses, so a test replaces a field, not a module.

    `run` is the probe subprocess.
    """

    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run


class CheckResult(NamedTuple):
    """One tag's health.

    Attributes:
        state: what the verdict counts.
        detail: the line an operator reads.
        inputs: what failed, by name (`lib.failing_inputs`). Empty for a tag that did not fail,
            and for a failure the probe could not name whole.
    """

    state: str
    detail: str
    inputs: frozenset[str] = frozenset()


class Failure(NamedTuple):
    """One unhealthy tag.

    `rolling` is True when the only fault is a rollout in progress, so asking again can pass.
    """

    tag: str
    rolling: bool = False


# How the gate's count line names each `check_one` state.
COUNTED_AS = {"ok": "healthy", "unreadable": "not graded", "rolling": "rolling out"}
# The state of each probe exit code. Any other code reads `unhealthy`.
STATES = {
    0: "ok",
    PROBE_NOT_APPLICABLE: "skipped",
    PROBE_ROLLING: "rolling",
    PROBE_UNREADABLE: "unreadable",
}


class GateResult(NamedTuple):
    """The landing's headline verdict, a count line, and a line per tag not healthy.

    A healthy or skipped tag is only counted, so a broad landing's log stays short.

    `unreadable` is True when a probe could not read its store (`PROBE_UNREADABLE`), so at
    least one tag was not graded at all. Prometheus rolling under the gate is the usual cause,
    and the next ask answers. The probe also answers so when the tree it ran in holds an older
    role definition than `origin/master` (`health_checkout.STALE_CHECKOUT`), which the next
    ask's newer snapshot clears. `failures` may name a tag beside it.

    `failures` holds each tag found unhealthy. An unsettled gate that ran no probe names none.
    """

    settled: bool
    lines: list[str]
    unreadable: bool = False
    failures: tuple[Failure, ...] = ()


def _probe(tag: str, tools: GateTools, tree: Path) -> tuple[int, str, frozenset[str]]:
    """Run `tree`'s probe.py health for `tag`: (exit code, first line, failing inputs)."""
    try:
        res = tools.run(
            snapshot_uv.argv(
                tree, "python", "scripts/diagnostics/probe.py", "health", tag
            ),
            cwd=tree,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        line = f"{tag}: probe.py health timed out after {PROBE_TIMEOUT_S}s"
        return 1, line, frozenset()
    if res.returncode == PROBE_UNREADABLE and (res.stderr or "").strip():
        # Take the last stderr line, because `uv run` can print warnings ahead of it.
        return res.returncode, res.stderr.strip().splitlines()[-1], frozenset()
    out = (res.stdout or res.stderr or "").strip()
    inputs = failing_inputs.parse(out) if res.returncode else frozenset()
    return res.returncode, out.splitlines()[0] if out else "", inputs


def check_one(
    tag: str,
    tools: GateTools | None = None,
    cwd: Path | None = None,
) -> CheckResult:
    """One tag's state ('ok'|'unhealthy'|'rolling'|'unreadable'|'skipped') and probe.py's first line.

    `unreadable` is probe.py's `PROBE_UNREADABLE`: it could not reach the store it reads, so
    the workload was not graded. That is no verdict on the workload, healthy or not.

    `cwd` is the checkout the probe runs in, defaulting to this file's own. It decides WHICH
    TREE THE ROLE'S MANIFESTS ARE RENDERED FROM, because `scripts/diagnostics/probe.py` is
    named relatively here and `probe_lib.health` derives every path it reads from the probe.py
    it resolved: a role whose workloads exist only in a commit this checkout has not pulled
    enumerates nothing and reads as `skipped`. A landing that deployed a snapshot of its merge
    commit passes that snapshot, so the workload list comes from the tree that was deployed.

    A tag that declares no workload is `skipped`.
    """

    code, line, inputs = _probe(tag, tools or GateTools(), cwd or REPO)
    return CheckResult(STATES.get(code, "unhealthy"), line, inputs)


def gate(
    tags: list[str],
    tools: GateTools | None = None,
    cwd: Path | None = None,
) -> GateResult:
    """(settled, report_lines). `settled` is the landing's headline verdict.

    `cwd` is the checkout the probe renders the role's manifests from; `check_one` carries the
    argument and the reason. None renders the checkout this file lives in.
    """
    lines, counted, failures = [], [], []
    unreadable = False
    with ThreadPoolExecutor(PROBES_AT_ONCE) as pool:
        results = pool.map(lambda tag: check_one(tag, tools=tools, cwd=cwd), tags)
    for tag, (state, detail, inputs) in zip(tags, results, strict=True):
        counted.append((tag, COUNTED_AS.get(state, state)))
        if state in ("ok", "skipped"):
            continue
        if state == "unreadable" and STALE_CHECKOUT in detail:
            lines.append(
                f"{tag}: not graded -- the gate's tree is older than origin/master: {detail}"
            )
            unreadable = True
            continue
        if state == "unreadable":
            lines.append(
                f"{tag}: not graded -- probe.py health could not read its store: {detail}"
            )
            unreadable = True
            continue
        lines.append(detail or f"{tag}: {state}")
        if inputs:
            lines.append(f"{tag}: failing: {', '.join(sorted(inputs))}")
        failures.append(Failure(tag, rolling=state == "rolling"))
    if counted:
        lines.insert(0, f"health: {grouped(counted, named_up_to=0)}")
    return GateResult(
        not (failures or unreadable),
        lines,
        unreadable=unreadable,
        failures=tuple(failures),
    )
