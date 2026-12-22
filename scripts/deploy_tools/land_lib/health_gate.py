"""The health gate a landing ends with: `probe.py health` for every tag a promotion applied.

Each tag's state is `ok`, `unhealthy`, `unreadable` (the probe could not read its store) or
`skipped` (the tag declares no workload), and `gate` folds them into one verdict.

Run: uv run pytest scripts/deploy_tools/tests/test_land_health_gate.py
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple


from lib.repo_paths import HOST_VARS, REPO
from lib.estate import Estate, Inventory
from lib.inventory_lists import PI_HOST, pi_entries_in
from lib.render_guard import entry_tags, services_file
from lib.summary import grouped
from diagnostics.probe_lib.health_checkout import STALE_CHECKOUT
from lib.exit_codes import PROBE_NOT_APPLICABLE, PROBE_UNREADABLE
from lib import failing_inputs, snapshot_uv

# `check_one` reads the inventory from whichever tree the probe renders from, so it needs the path
# relative to a checkout root.
HOST_VARS_REL = HOST_VARS.relative_to(REPO)


def tag_platforms(tag: str, host_vars: Path) -> set[str]:
    """The platforms that declare `tag` in the tree whose host_vars are `host_vars`.

    `k8s` for a `k8s/services.yml` entry, `docker` for an entry of the Pi's
    `compose_services`, and empty for a tag neither declares. A Docker-only tag has nothing on
    the cluster to check, and probing it there first could find a same-named cluster workload
    (the cluster's own wg-easy) and report the Pi's undeployed container healthy.
    """
    estate = Estate(Inventory(host_vars=host_vars, services=services_file(host_vars)))
    pi = estate.own_vars(PI_HOST)
    sources = {
        "k8s": estate.services,
        "docker": pi_entries_in(pi) if pi else [],
    }
    return {
        platform
        for platform, entries in sources.items()
        if any(tag in entry_tags(e) for e in entries)
    }


# Floor set by the alert plane: up to 90s for a fresh probe sample, a 60s re-read, and a second
# probe wait, plus render and kubectl reads.
PROBE_TIMEOUT_S = 300


@dataclass(frozen=True)
class GateTools:
    """The two boundaries the health gate crosses, so a test replaces a field, not a module.

    `run` is the probe subprocess; `tag_platforms` reads the inventory. Both default to the
    real implementation, the way `land_lib.tools.Tools` does.
    """

    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    # Takes the inventory as a keyword because which tree answers is decided per call.
    tag_platforms: Callable[..., set[str]] = field(
        default=lambda tag, host_vars: tag_platforms(tag, host_vars)
    )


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
    """One unhealthy tag, with the `inputs` of its `CheckResult`."""

    tag: str
    inputs: frozenset[str] = frozenset()


# How the gate's count line names each `check_one` state.
COUNTED_AS = {"ok": "healthy", "unreadable": "not graded"}


class GateResult(NamedTuple):
    """The landing's headline verdict, a count line, and a line per tag not healthy.

    A healthy or skipped tag is only counted, so a broad landing's log stays short.

    `unreadable` is True when a probe could not read its store (`PROBE_UNREADABLE`), so at
    least one tag was not graded at all. Prometheus rolling under the gate is the usual cause,
    and a re-run a minute later answers. `failures` may name a tag beside it.

    `stale` is True when the probe refused at least one ungraded tag because the tree it ran
    in holds an older role definition than `origin/master` (`health_checkout.STALE_CHECKOUT`).
    A re-run from that same tree refuses again, so it is no store that will answer shortly.
    `unreadable` is True with it.

    `failures` holds each tag found unhealthy. An unsettled gate that ran no probe names none.
    """

    settled: bool
    lines: list[str]
    unreadable: bool = False
    stale: bool = False
    failures: tuple[Failure, ...] = ()


def check_one(
    tag: str,
    tools: GateTools | None = None,
    platforms: set[str] | None = None,
    cwd: Path | None = None,
) -> CheckResult:
    """One tag's state ('ok'|'unhealthy'|'unreadable'|'skipped') and probe.py's first line.

    `unreadable` is probe.py's `PROBE_UNREADABLE`: it could not reach the store it reads, so
    the workload was not graded. That is no verdict on the workload, healthy or not.

    `cwd` is the checkout the probe runs in, defaulting to this file's own. It decides WHICH
    TREE THE ROLE'S MANIFESTS ARE RENDERED FROM, because `scripts/diagnostics/probe.py` is
    named relatively here and `probe_lib.health` derives every path it reads from the probe.py
    it resolved: a role whose workloads exist only in a commit this checkout has not pulled
    enumerates nothing and reads as `skipped`. A landing that deployed a snapshot of its merge
    commit passes that snapshot, so the workload list comes from the tree that was deployed.

    `platforms` is the set of platforms that declare the tag (`tag_platforms`), read when not
    given from the inventory of that SAME tree -- both halves of one verdict come from the tree
    that was deployed. It decides which probe may answer:

      - {'docker'} probes the Pi only, and a miss there is `unhealthy`, never `skipped`. The
        k8s probe is not consulted at all: a Docker-only tag has no role under k8s/roles/, so
        probe.py falls back to guessing a workload by the tag's name, and a same-named cluster
        workload answers for it, so the gate would report the Pi's undeployed container
        healthy.
      - {'k8s'} probes the cluster only, `skipped` when the role declares no workload.
      - both probes both, and each side's own rule applies. A failure on the Pi names no
        input, so the tag's `inputs` are the cluster's only when the Pi side is healthy.
      - neither (a block tag, a typo --skip-tag-check let through) keeps the old order: k8s
        first, --docker second, `skipped` only when BOTH say the tag isn't that kind of
        workload.
    """

    tools = tools or GateTools()
    tree = cwd or REPO

    def probe(extra: list[str]) -> tuple[int, str, frozenset[str]]:
        """Run probe.py health for `tag` with `extra`: (exit code, first line, failing inputs)."""
        try:
            res = tools.run(
                snapshot_uv.argv(
                    tree,
                    "python",
                    "scripts/diagnostics/probe.py",
                    "health",
                    tag,
                    *extra,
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

    def graded(code: int) -> str:
        if code == 0:
            return "ok"
        return "unreadable" if code == PROBE_UNREADABLE else "unhealthy"

    if platforms is None:
        # Use the tree the probe renders from, not this checkout's inventory: a PR adding a Pi
        # service and its compose_services entry reads `set()` on the primary and probes k8s first.
        platforms = tools.tag_platforms(tag, host_vars=(cwd or REPO) / HOST_VARS_REL)

    if platforms == {"docker"}:
        code, line, inputs = probe(["--docker"])
        return CheckResult(graded(code), line, inputs)

    if platforms == {"k8s"}:
        code, line, inputs = probe([])
        if code == PROBE_NOT_APPLICABLE:
            return CheckResult("skipped", line)
        return CheckResult(graded(code), line, inputs)

    if platforms == {"docker", "k8s"}:
        k8s_code, k8s_line, inputs = probe([])
        docker_code, docker_line, _ = probe(["--docker"])
        line = f"{k8s_line}; {docker_line}"
        states = {graded(docker_code)}
        if k8s_code != PROBE_NOT_APPLICABLE:
            states.add(graded(k8s_code))
        # One side found unhealthy outranks the other side being unreadable.
        for state in ("unhealthy", "unreadable"):
            if state in states:
                named = inputs if docker_code == 0 else frozenset()
                return CheckResult(state, line, named)
        return CheckResult("ok", line)

    code, line, inputs = probe([])
    if code == 0:
        return CheckResult("ok", line)
    if code == PROBE_NOT_APPLICABLE:
        code, line, inputs = probe(["--docker"])
        if code == 0:
            return CheckResult("ok", line)
        if code == PROBE_NOT_APPLICABLE:
            return CheckResult("skipped", line)
    return CheckResult(graded(code), line, inputs)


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
    unreadable = stale = False
    for tag in tags:
        state, detail, inputs = check_one(tag, tools=tools, cwd=cwd)
        counted.append((tag, COUNTED_AS.get(state, state)))
        if state in ("ok", "skipped"):
            continue
        if state == "unreadable" and STALE_CHECKOUT in detail:
            lines.append(
                f"{tag}: not graded -- the gate's tree is older than origin/master: {detail}"
            )
            unreadable = stale = True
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
        failures.append(Failure(tag, inputs))
    if counted:
        lines.insert(0, f"health: {grouped(counted, named_up_to=0)}")
    return GateResult(
        not (failures or unreadable),
        lines,
        unreadable=unreadable,
        stale=stale,
        failures=tuple(failures),
    )
