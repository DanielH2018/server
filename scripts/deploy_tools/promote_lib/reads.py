"""Every fact `promote.py decide` reads, as `Reads`, and the live reads against the forge and git.

`decide` takes a `Reads`, so a test replaces one field and the decision never learns where a
fact came from. `live_reads` builds the one the CLI runs, over `forge.py` and the checkout.
`prod_commit` reads the commit a tag's revision annotation names, for `prod` and `last-good`
here and for `land.sh`'s pin gate. `promote.py` re-exports every public name.
"""

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


from lib import host_modules
from lib import removes_object
from lib.git import git
from lib import cluster_pin
from lib.cluster_pin import Pin

from ci_verdict import WorkflowRun
from deploy_tools import forge
from deploy_tools import forge_state
from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from deploy_tools.promote_lib import forward_only, reboot_window
from deploy_tools.promotion_window import Schedule
from deploy_tools.promote_lib.ci_contexts import CI_CONTEXTS_SOURCE, read_ci_contexts
from deploy_tools.promote_lib.prune import ReadError

HOLD_VARIABLE = forge_state.HOLD_VARIABLE
WORKFLOW = "promote.yml"
MASTER_REF = "origin/master"


@dataclass(frozen=True)
class Reads:
    """Every fact `decide` reads, one callable each, so a read happens only when needed.

    Each callable returns a value, returns None for absent where absence means something, or
    raises one of READ_ERRORS.

    Attributes:
        hold: DEPLOY_HOLD's value, or None when the variable does not exist.
        contexts: the required check-run names.
        prod: the commit `prod` names, or None when the tag does not exist.
        tip: the commit master's tip names.
        is_ancestor: whether the first commit is an ancestor of the second, or equal to it.
        walk: the commits after the first one (all of history when it is None) up to and
            including the second, newest first.
        changed_paths: the paths a commit changes against its first parent.
        tag: the digest of `sha-<C>`, or None when the tag does not exist.
        check_runs: GitHub's check-runs for C.
        verify: returns when the signature on a digest verifies, and raises otherwise.
        digest: the digest a tag such as `prod` or `last-good` names, or None when absent.
        not_found: the `x-github-request-id` and `Date` of the 404 a tag's last read got
            (`forge.Registry.not_found`).
        bundle: the files of the bundle a digest names, or None when it is absent.
        declared: the objects a `Removes-Object` line declares on the commits after the
            first one up to and including the second.
        last_good_commit: the commit `last-good` names, read only once its digest was, so a
            404 raises.
        forward_only: the tags whose role sets `flux_forward_only: true` at a commit.
        pins: each forward-only pin at a commit (`cluster_pin.pins_at`).
        pulls: the PRs GitHub associates with a commit.
        gate_status: the newest `homelab/upgrade-gates` status on a commit as
            `(state, updated_at)`, or None.
        statuses: the newest status per context on a commit, as `{context: state}`, for the
            record of `prod`'s `flux/<name>` statuses that `verify` excuses from (H1.1i).
        other_runs: the in-progress runs of `promote.yml`, other than the one
            `GITHUB_RUN_ID` names, whose `promote` job has completed and some other job has
            not (`runs_past_decide`).
        reboot: the weekly reboot's schedule, from which T's no-promotion window derives.
        now: the wall-clock time, for the gate status's age bound and the reboot window.
        sleep: waits the given seconds, before a retried read and between polls of a
            verification in flight.
        clock: monotonic seconds.
    """

    hold: Callable[[], str | None]
    contexts: Callable[[], list[str]]
    prod: Callable[[], str | None]
    tip: Callable[[], str]
    is_ancestor: Callable[[str, str], bool]
    walk: Callable[[str | None, str], list[str]]
    changed_paths: Callable[[str], list[str]]
    tag: Callable[[str], str | None]
    check_runs: Callable[[str], list[forge.CheckRun]]
    verify: Callable[[str], None]
    digest: Callable[[str], str | None]
    not_found: Callable[[str], str]
    bundle: Callable[[str], dict[str, bytes] | None]
    declared: Callable[[str, str], frozenset[str]]
    last_good_commit: Callable[[], str]
    forward_only: Callable[[str], frozenset[str]]
    pins: Callable[[str], Mapping[str, Pin | None]]
    pulls: Callable[[str], list[dict]]
    gate_status: Callable[[str], tuple[str, datetime] | None]
    statuses: Callable[[str], dict[str, str]]
    other_runs: Callable[[], list[WorkflowRun]]
    reboot: Callable[[], Schedule]
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


def prod_commit(manifest: dict | None) -> str | None:
    """The commit a `prod` manifest's revision annotation names, or None for no manifest.

    Raises:
        ReadError: the manifest has no annotation, or one not of the form
            `master@sha1:<40 hex>`.
    """
    if manifest is None:
        return None
    try:
        return forge_state.commit_of(manifest.get("annotations"))
    except ValueError as err:
        raise ReadError(f"prod's manifest has {err}") from err


def last_good_commit(registry: forge.Registry) -> str:
    """The commit `last-good` names, for a run that has already read the tag's digest.

    Raises:
        forge.ForgeError: the read failed or answered 404, which no run's delete explains.
        ReadError: as `prod_commit` does.
    """
    commit = prod_commit(registry.manifest(LAST_GOOD_TAG))
    if commit is None:
        raise forge.ForgeError(
            f"{LAST_GOOD_TAG} reads absent after its digest was read; no run deletes it, so "
            f"GHCR's 404 ({registry.not_found(LAST_GOOD_TAG)}) is a failed read"
        )
    return commit


def runs_past_decide(f: forge.Forge) -> list[WorkflowRun]:
    """The other in-progress promote runs whose `promote` job has completed and some job has not.

    A later run whose `promote` job is queued behind this `decide`, on the job's concurrency
    group, is in progress too but has moved nothing, so it is left out. So is a run GitHub
    still lists as in progress after every one of its jobs completed: it can settle nothing.
    """
    own = os.environ.get("GITHUB_RUN_ID", "")
    past = []
    for run in f.github.runs(WORKFLOW, "in_progress"):
        if str(run.id) == own:
            continue
        jobs = [
            (job.get("name"), job.get("status")) for job in f.github.run_jobs(run.id)
        ]
        if ("promote", "completed") in jobs and any(
            status != "completed" for _, status in jobs
        ):
            past.append(run)
    return past


def git_read(repo: Path, *args: str) -> str:
    proc = git(*args, cwd=repo, check=False)
    if proc.returncode != 0:
        raise ReadError(
            f"git {' '.join(args)} exited {proc.returncode}: {proc.stderr.strip()}"
        )
    return proc.stdout


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    proc = git(
        "merge-base", "--is-ancestor", ancestor, descendant, cwd=repo, check=False
    )
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    # 128 is an object a shallow checkout lacks, or a name that resolves to nothing.
    raise ReadError(
        f"git merge-base --is-ancestor {ancestor} {descendant} exited {proc.returncode}: "
        f"{proc.stderr.strip()}"
    )


def walk(repo: Path, prod: str | None, tip: str) -> list[str]:
    # First-parent: master is squash-merged, and a merged branch's own commits were never
    # published. Ancestry-path keeps only commits that descend from prod's.
    args = ["rev-list", "--first-parent", tip]
    if prod is not None:
        args = ["rev-list", "--first-parent", "--ancestry-path", f"{prod}..{tip}"]
    return git_read(repo, *args).split()


def live_reads(
    f: forge.Forge,
    repo: Path,
    master_ref: str = MASTER_REF,
    now: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Reads:
    """The reads `promote.py decide` makes, against the forge and the checkout at `repo`.

    `now`, when given, fixes the time the gate status's age is measured from. `sleep` waits
    before a retried read and between polls of a verification in flight.
    """
    return Reads(
        now=(lambda: now) if now is not None else (lambda: datetime.now(UTC)),
        sleep=sleep,
        hold=lambda: f.github.variable(HOLD_VARIABLE),
        contexts=lambda: read_ci_contexts(repo / CI_CONTEXTS_SOURCE),
        prod=lambda: prod_commit(f.registry.manifest(PROD_TAG)),
        tip=lambda: git_read(
            repo, "rev-parse", "--verify", f"{master_ref}^{{commit}}"
        ).strip(),
        is_ancestor=lambda a, b: is_ancestor(repo, a, b),
        walk=lambda prod, tip: walk(repo, prod, tip),
        changed_paths=lambda sha: git_read(
            repo, "diff", "--no-renames", "--name-only", f"{sha}^1", sha
        ).splitlines(),
        tag=lambda sha: f.registry.digest(f"sha-{sha}"),
        check_runs=f.github.check_runs,
        verify=f.cosign.verify,
        digest=f.registry.digest,
        not_found=f.registry.not_found,
        bundle=f.registry.bundle,
        declared=lambda prod, t: removes_object.declared(
            git_read(repo, "log", "--format=%B", f"{prod}..{t}")
        ),
        last_good_commit=lambda: last_good_commit(f.registry),
        forward_only=lambda sha: forward_only.forward_only_roles(repo, sha),
        pins=lambda sha: cluster_pin.pins_at(sha, repo),
        pulls=f.github.commit_pulls,
        gate_status=lambda sha: f.github.status(sha, forward_only.GATE_STATUS_CONTEXT),
        statuses=f.github.statuses,
        other_runs=lambda: runs_past_decide(f),
        reboot=lambda: reboot_window.read_schedule(repo),
    )
