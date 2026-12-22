"""Whether a commit's CI is green, and which ancestor a gate may choose when the tip is not.

Every reader parses GitHub's check-runs into `CheckRun`, its check suites into `CheckSuite`,
its commit statuses into `CommitStatus` and its workflow runs into `WorkflowRun` where it
fetches them. `ci_verdict`
reduces ONE commit's runs to a `CIVerdict` over the required contexts, and `CheckRun.state` is
the one rule for what a single run says. `ci_walk_candidates` bounds the ancestor walk that runs
when the tip is not green. Stdlib only and importing nothing first-party, because the host
packages' builder grades the same rule and `homelab-checkout-sync` grades the fetched tip with it.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

# ── CI gate ───────────────────────────────────────────────────────────────────────────────────
# A GitHub check-run conclusion that counts as "this commit is good". `skipped` and `neutral` are
# passes on purpose: ci.yml's renovate-config job runs unconditionally but gates its real work on a
# per-PR step condition, so it legitimately reports a non-`success` completion.
_CI_PASS_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})
# NOT failures: no verdict for this SHA. A commit reads cancelled when a person cancels, a job times
# out or a force-push supersedes it; a push GitHub never ran CI for has None.
_CI_NO_VERDICT_CONCLUSIONS = frozenset(
    {"cancelled", "stale", "skipped_by_concurrency", None}
)

# DECIDED: the verdict readers apply the gate job's own rule to the jobs' check-runs when the gate
# job has not concluded. The gate aggregates its `needs` in about 3 seconds but needs a
# runner of its own: it can sit queued for minutes after every real job finished, so landings
# give up with `ci-timeout`. GitHub has no queue priority, so creating the gate job earlier
# would not help. The gate job stays, for branch protection, and a concluded gate is believed,
# with one exception: a gate that failed only because its own
# run was cancelled. The gate is `if: always()`, so a cancelled run still runs it, and it fails on
# the cancelled needs, so `land.sh` ends `pr-ci-red` on a head that no job failed on.
# `ci_verdict` leaves that gate out once its `read_suites` reader shows
# the gate's check suite concluded `cancelled`. A cancelled need alone does not prove it: GitHub
# reports a job past its `timeout-minutes` as `cancelled` too, on a run nobody cancelled. Both
# readers pass `read_suites`: `await_ci.verdict_for` and `CheckoutSync.verdict`.
# The rule lives in THIS module because it is the one module both runtimes import: the
# checkout-sync component ships `hosts/lib/` modules only, so a rule under `scripts/` would not
# exist on the host, while `scripts/deploy_tools/await_ci.py` already imports this file.
# ENFORCED: `tests/repo/ci_workflows/test_ci_jobs_verdict_matches_gate.py` holds the names below equal
# to the gate's `needs` in .github/workflows/ci.yml and runs the gate's own script against
# `jobs_verdict`.
CI_GATE_NAME = "prek (lint + validate + tests + secrets)"
# The check-run name of the `prove` job, whose `proven` output the gate reads.
CI_PROVE_JOB = "prove the pushed tree was tested"
# GitHub names a matrix leg's check-run after the leg, so each leg is listed.
CI_GATE_NEEDS_JOBS = frozenset(
    {
        "hooks (lint + validate + secrets + docs)",
        "PR gates (cross-plane order + cluster pins)",
        "plan the pytest legs",
        "pytest (shard 1)",
        "pytest (shard 2)",
        "pytest (shard 3)",
        "pytest (shard 4)",
        "pytest (shard 5)",
        "pytest (shard 6)",
        "actions lockfile (gh actions-lock --verify)",
        "flux round trip (placeholder render against stub render)",
        "sops-manifest-type-proof (an all-digit stringData value stays a string)",
        "build the host packages (render, nfpm, lint)",
        "host_packages (26.04, 3.14)",
        "host_packages_bootstrap (26.04, 3.14)",
        "host_tools_arm64",
    }
)
CI_BUILD_JOB = "build the host packages (render, nfpm, lint)"
# Beside a succeeded build, such a job skips only when the build had no work for it (a check-run
# carries no job output).
CI_BUILD_READER_JOBS = frozenset(
    {
        "host_packages (26.04, 3.14)",
        "host_packages_bootstrap (26.04, 3.14)",
        "host_tools_arm64",
    }
)


def _legs(prefix: str) -> frozenset[str]:
    return frozenset(n for n in CI_GATE_NEEDS_JOBS if n.startswith(prefix))


def _leg_number(leg: str) -> int:
    """The N of a `CI_PYTEST_LEGS` name, `pytest (shard N)`."""
    return int(leg.removeprefix("pytest (shard ").removesuffix(")"))


# A matrix job skipped at job level gets ONE check-run named after the job (its unexpanded `name:`
# or id), not its legs. Each name stands for every leg it maps to.
CI_PYTEST_LEGS = _legs("pytest (shard ")
CI_SKIPPED_MATRIX_JOBS = {
    "pytest (shard ${{ matrix.shard }})": CI_PYTEST_LEGS,
    "hooks (${{ matrix.checks }})": _legs("hooks ("),
    "host_packages (${{ matrix.release }}, ${{ matrix.python }})": _legs(
        "host_packages ("
    ),
    "host_packages_bootstrap (${{ matrix.release }}, ${{ matrix.python }})": _legs(
        "host_packages_bootstrap ("
    ),
}


class CIVerdict(StrEnum):
    """One commit's CI verdict. The values are the words the CLIs print and ci-cache.json holds."""

    PASS = "pass"
    PENDING = "pending"
    FAIL = "fail"


class RunState(StrEnum):
    """What one check-run says about its commit. `ci_verdict` counts SKIPPED as a pass."""

    PASS = "pass"
    SKIPPED = "skipped"
    PENDING = "pending"
    FAIL = "fail"


@dataclass(frozen=True)
class CheckRun:
    """One check-run, parsed from GitHub's REST listing or from a PR's status rollup.

    Attributes:
        name: the check-run name, which branch protection calls a context.
        status: lowercase; `completed` once the run finished.
        conclusion: lowercase, or None while the run has none.
        suite_id: the check suite's id, or None when the source carries none.
        url: the page a rollup node links the check to, a job's page for an Actions run;
            "" from the REST listing.
        commit_status: whether the source is a commit status, which any token can post
            with no CI run behind it.
    """

    name: str
    status: str
    conclusion: str | None
    suite_id: int | None = None
    url: str = ""
    commit_status: bool = False

    @classmethod
    def parse(cls, raw: object) -> CheckRun:
        """One entry of the REST `check_runs` listing.

        Raises:
            ValueError: the entry is not a JSON object.
        """
        if not isinstance(raw, dict):
            raise ValueError(f"a check-run is not an object: {raw!r}")
        suite = raw.get("check_suite")
        suite_id = suite.get("id") if isinstance(suite, dict) else None
        return cls(
            name=str(raw.get("name") or ""),
            status=str(raw.get("status") or "").lower(),
            conclusion=str(raw.get("conclusion") or "").lower() or None,
            suite_id=suite_id if type(suite_id) is int else None,
        )

    @classmethod
    def from_rollup(cls, node: object) -> CheckRun:
        """One `statusCheckRollup` node of `gh pr view`.

        A CheckRun node carries an uppercase `conclusion`, empty until it completes. A
        StatusContext node carries only `context` and `state`, where PENDING and EXPECTED
        mean it has not finished.

        Raises:
            ValueError: the node is not a JSON object.
        """
        if not isinstance(node, dict):
            raise ValueError(f"a rollup check is not an object: {node!r}")
        conclusion = str(node.get("conclusion") or "").lower() or None
        if conclusion is None and node.get("state"):
            state = str(node["state"]).lower()
            conclusion = None if state in ("pending", "expected") else state
        status = "completed" if conclusion else str(node.get("status") or "").lower()
        return cls(
            str(node.get("name") or node.get("context") or ""),
            status,
            conclusion,
            url=str(node.get("detailsUrl") or node.get("targetUrl") or ""),
            commit_status="context" in node,
        )

    @property
    def state(self) -> RunState:
        """The run's state. A conclusion no set names, such as `action_required`, is FAIL."""
        if self.status != "completed" or self.conclusion in _CI_NO_VERDICT_CONCLUSIONS:
            return RunState.PENDING
        if self.conclusion == "skipped":
            return RunState.SKIPPED
        if self.conclusion in _CI_PASS_CONCLUSIONS:
            return RunState.PASS
        return RunState.FAIL

    @property
    def no_verdict(self) -> bool:
        """Whether the run completed in a conclusion that says nothing about the SHA."""
        return (
            self.status == "completed" and self.conclusion in _CI_NO_VERDICT_CONCLUSIONS
        )

    @property
    def passed(self) -> bool:
        """Whether the run finished in a conclusion that counts as green, a skip included."""
        return self.state in (RunState.PASS, RunState.SKIPPED)


def parse_check_runs(raw: list) -> list[CheckRun]:
    """Every entry of a REST `check_runs` listing, parsed; a non-object entry raises ValueError."""
    return [CheckRun.parse(entry) for entry in raw]


def parse_rollup(raw: object) -> list[CheckRun]:
    """A PR's `statusCheckRollup` as `gh` prints it, each node parsed; null is no checks.

    A list of REST commit statuses parses the same way, because a status carries the
    `context` and `state` of a StatusContext node.

    Raises:
        ValueError: the rollup is neither a list nor null, or a node is not a JSON object.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"a status rollup is not a list: {raw!r}")
    return [CheckRun.from_rollup(node) for node in raw]


def checks_verdict(checks: Iterable[CheckRun]) -> CIVerdict | None:
    """Every check on one head reduced with no required set, for a reader that shows a PR's CI.

    Any failed check is FAIL. Otherwise a check that is unfinished or ended with no verdict
    is PENDING. A passed commit status counts for nothing, because one such as
    `homelab/landing-attempt/<pr>` is posted before any CI runs.

    Returns:
        The verdict, or None when the head holds no check other than passed commit statuses.
    """
    states = {c.state for c in checks if not (c.commit_status and c.passed)}
    if not states:
        return None
    if RunState.FAIL in states:
        return CIVerdict.FAIL
    if RunState.PENDING in states:
        return CIVerdict.PENDING
    return CIVerdict.PASS


@dataclass(frozen=True)
class CheckSuite:
    """One check suite of a commit, parsed from GitHub's REST listing.

    A commit has one suite per workflow run and one per app that reports checks on it. The
    suite outlives a run cancelled before any job registered a check-run.

    Attributes:
        id: the suite's id, which a `CheckRun` carries as `suite_id`; None when absent.
        status: lowercase; `completed` once the suite finished.
        conclusion: lowercase, or None while the suite has none.
        run_count: how many check-runs the suite registered.
        app: the slug of the app that owns the suite, or "" when the listing names none.
    """

    id: int | None
    status: str
    conclusion: str | None
    run_count: int
    app: str

    @classmethod
    def parse(cls, raw: object) -> CheckSuite:
        """One entry of the REST `check_suites` listing.

        Raises:
            ValueError: the entry is not a JSON object.
        """
        if not isinstance(raw, dict):
            raise ValueError(f"a check suite is not an object: {raw!r}")
        suite_id, count, app = (
            raw.get("id"),
            raw.get("latest_check_runs_count"),
            raw.get("app"),
        )
        return cls(
            id=suite_id if type(suite_id) is int else None,
            status=str(raw.get("status") or "").lower(),
            conclusion=str(raw.get("conclusion") or "").lower() or None,
            run_count=count if type(count) is int else 0,
            app=str(app.get("slug") or "") if isinstance(app, dict) else "",
        )

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    @property
    def cancelled(self) -> bool:
        """Whether the suite's own conclusion says its run was cancelled."""
        return self.conclusion == "cancelled"

    @property
    def ended_without_a_run(self) -> bool:
        """Whether the suite finished with no verdict before any check-run registered."""
        return (
            self.completed
            and self.conclusion in _CI_NO_VERDICT_CONCLUSIONS
            and not self.run_count
        )

    @property
    def from_actions(self) -> bool:
        """Whether GitHub Actions owns the suite, so a workflow run exists for the commit."""
        return self.app == "github-actions"


def parse_check_suites(raw: list) -> list[CheckSuite]:
    """Every entry of a REST `check_suites` listing, parsed; a non-object entry raises ValueError."""
    return [CheckSuite.parse(entry) for entry in raw]


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


_EARLIEST = datetime.min.replace(tzinfo=UTC)


def _moment(value: object) -> datetime:
    """An ISO 8601 time, or the earliest time when missing, malformed or without an offset."""
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return _EARLIEST
    return moment if moment.tzinfo is not None else _EARLIEST


@dataclass(frozen=True)
class CommitStatus:
    """One commit status, parsed from GitHub's REST statuses listing or its combined status.

    Attributes:
        context: the name the status reports under; "" when absent.
        state: `pending`, `success`, `failure` or `error`; "" when absent.
        creator: the login of the account that posted it, or None when GitHub names none.
        description: "" when absent.
        target_url: "" when absent.
        updated_at: the earliest time when missing or malformed, so an age bound refuses it.
    """

    context: str
    state: str
    creator: str | None
    description: str
    target_url: str
    updated_at: datetime

    @classmethod
    def parse(cls, raw: object) -> CommitStatus:
        """One entry of the REST `statuses` listing, or of the combined status's `statuses`.

        Raises:
            ValueError: the entry is not a JSON object.
        """
        if not isinstance(raw, dict):
            raise ValueError(f"a commit status is not an object: {raw!r}")
        creator = raw.get("creator")
        login = creator.get("login") if isinstance(creator, dict) else None
        return cls(
            context=_text(raw.get("context")),
            state=_text(raw.get("state")),
            creator=login if isinstance(login, str) else None,
            description=_text(raw.get("description")),
            target_url=_text(raw.get("target_url")),
            updated_at=_moment(raw.get("updated_at")),
        )


def parse_commit_statuses(raw: list) -> list[CommitStatus]:
    """Every entry of a REST `statuses` listing, parsed; a non-object entry raises ValueError."""
    return [CommitStatus.parse(entry) for entry in raw]


@dataclass(frozen=True)
class WorkflowRun:
    """One GitHub Actions workflow run, from REST or from `gh run list --json`.

    Attributes:
        id: the run's id, or None when the source carries none.
        status: lowercase; `completed` once the run finished.
        conclusion: lowercase, or None while the run has none.
        head_sha: the commit the run tested; "" when absent.
        url: the run's page; "" when absent.
        attempt: the attempt this listing describes, 1 for a run never re-run or when absent.
        head_branch: the branch the run was started for; "" when absent.
        name: the workflow's name; "" when absent.
        created_at: when the run was created; the earliest time when missing or malformed.
        started_at: when this attempt started; the earliest time when missing or malformed.
        repository: the repository's `owner/name`; "" when absent, as `gh` never names it.
        head_tree: the tree id of `head_sha`; "" when absent, as `gh` never names it.
    """

    id: int | None
    status: str
    conclusion: str | None
    head_sha: str
    url: str
    attempt: int = 1
    head_branch: str = ""
    name: str = ""
    created_at: datetime = _EARLIEST
    started_at: datetime = _EARLIEST
    repository: str = ""
    head_tree: str = ""

    @classmethod
    def parse(cls, raw: object) -> WorkflowRun:
        """One run, named the REST way (`head_sha`, `html_url`) or `gh`'s (`headSha`, `url`).

        Raises:
            ValueError: the run is not a JSON object.
        """
        if not isinstance(raw, dict):
            raise ValueError(f"a workflow run is not an object: {raw!r}")
        run_id = raw.get("id", raw.get("databaseId"))
        attempt = raw.get("run_attempt", raw.get("attempt"))
        repository = raw.get("repository")
        head_commit = raw.get("head_commit")
        return cls(
            id=run_id if type(run_id) is int else None,
            status=_text(raw.get("status")).lower(),
            conclusion=_text(raw.get("conclusion")).lower() or None,
            head_sha=_text(raw.get("head_sha") or raw.get("headSha")),
            url=_text(raw.get("html_url") or raw.get("url")),
            attempt=attempt if type(attempt) is int and attempt > 0 else 1,
            head_branch=_text(raw.get("head_branch") or raw.get("headBranch")),
            name=_text(raw.get("name")),
            created_at=_moment(raw.get("created_at") or raw.get("createdAt")),
            started_at=_moment(raw.get("run_started_at") or raw.get("startedAt")),
            repository=_text(
                repository.get("full_name") if isinstance(repository, dict) else None
            ),
            head_tree=_text(
                head_commit.get("tree_id") if isinstance(head_commit, dict) else None
            ),
        )

    @property
    def no_verdict(self) -> bool:
        """Whether the run completed in a conclusion that says nothing about the SHA."""
        return (
            self.status == "completed" and self.conclusion in _CI_NO_VERDICT_CONCLUSIONS
        )


def ci_state(run: WorkflowRun | None) -> str:
    """Reduce the newest master `ci.yml` run to `green`, `red`, `pending` or `no-verdict`.

    `None` (no run listed) is `pending`, because an empty list is never green
    (`docs/deploy/landing/landing.md`). Only a completed run with a real failing conclusion is `red`.
    """
    if run is None or run.status != "completed":
        return "pending"
    if run.conclusion == "success":
        return "green"
    if run.no_verdict:
        return "no-verdict"
    return "red"


def _without_superseded_no_verdicts(check_runs: list[CheckRun]) -> list[CheckRun]:
    """`check_runs` less each no-verdict run whose name passed or failed in another suite.

    A draft run cancelled beside the ready run on the same head otherwise holds every name it
    shares with that run at pending, after the ready run has decided them. A run still in
    progress is kept: it may yet fail. Runs of one name in one suite are matrix legs that share
    a check-run name, so a leg cancelled by its timeout is never superseded by a sibling that
    passed. A run with no suite id is superseded by nothing.
    """
    # DECIDED: a skip does not supersede a no-verdict run. A draft run's skip and the proven
    # path's skip look alike, so a cancelled ready run beside a skipped draft run stays pending.
    decided: dict[str, set[int | None]] = {}
    for run in check_runs:
        if run.state in (RunState.PASS, RunState.FAIL):
            decided.setdefault(run.name, set()).add(run.suite_id)

    def superseded(run: CheckRun) -> bool:
        other_suites = decided.get(run.name, set()) - {run.suite_id, None}
        return run.no_verdict and run.suite_id is not None and bool(other_suites)

    return [r for r in check_runs if not superseded(r)]


def jobs_verdict(check_runs: list[CheckRun]) -> CIVerdict:
    """The gate job's own pass condition, applied to the check-runs of the jobs it aggregates.

    Mirrors the `run:` script of the `prek` job in ci.yml. A job passes when it succeeded. A
    skipped job passes only when `prove` succeeded and every dependent skipped: each dependent
    skips only on `needs.prove.outputs.proven == 'true'` or a cancelled run, so a skip means
    `proven` was true, and a check-run cannot show that output itself. `prove` is skipped on a
    run that is neither a push nor a labelled pull request. A cancelled or failed `prove` (a runner fault) runs every dependent
    whatever `proven` says, so they must all pass.
    A `CI_BUILD_READER_JOBS` job that skipped beside a build that succeeded also passes: the
    build had no work for it. A skipped matrix job arrives as one check-run under its
    `CI_SKIPPED_MATRIX_JOBS` name, and counts as each of its legs skipped.
    Fail-closed: any failure is `fail`, a missing or unfinished job is
    `pending`, and a skipped job without that proof is `pending`, so the gate job's own
    conclusion decides it. A run starts only the `pytest` legs `pytest_plan` planned.
    The legs share one `if:` and start together, and every plan starts legs 1..k. Once one
    leg has run, a leg numbered past the highest leg with a run of its own was not planned and
    is left out, as the gate's aggregate result leaves it out. A missing leg below it is a gap
    no plan produces, so it stays required and the verdict is `pending`.
    A cancelled job beside a run of the same job that passed or failed in another suite is
    left out (`_without_superseded_no_verdicts`); a cancelled matrix leg is never left out.
    """
    check_runs = _without_superseded_no_verdicts(check_runs)
    states: dict[str, set[str]] = {}
    for run in check_runs:
        name = run.name
        if name in CI_SKIPPED_MATRIX_JOBS and run.state is RunState.SKIPPED:
            for leg in CI_SKIPPED_MATRIX_JOBS[name]:
                states.setdefault(leg, set()).add(RunState.SKIPPED)
        if name == CI_PROVE_JOB or name in CI_GATE_NEEDS_JOBS:
            # A cancelled or failed `prove` broke on the runner, and every dependent ran.
            unproven = name == CI_PROVE_JOB and run.conclusion in (
                "cancelled",
                "failure",
            )
            states.setdefault(name, set()).add("unproven" if unproven else run.state)
    if any(RunState.FAIL in s for s in states.values()):
        return CIVerdict.FAIL
    prove = states.get(CI_PROVE_JOB)
    if prove is None or RunState.PENDING in prove:
        return CIVerdict.PENDING
    built = RunState.PASS in states.get(CI_BUILD_JOB, set())
    skipped = 0
    # A draft run's job-level skip names every leg without being a run of any of them.
    own = {run.name for run in check_runs}
    planned = any(n in own and states[n] - {RunState.SKIPPED} for n in CI_PYTEST_LEGS)
    last_planned = len(CI_PYTEST_LEGS)
    if planned:
        last_planned = max(_leg_number(n) for n in CI_PYTEST_LEGS if n in own)
    for name in CI_GATE_NEEDS_JOBS:
        job = states.get(name)
        if name in CI_PYTEST_LEGS and _leg_number(name) > last_planned:
            continue
        if job is None or RunState.PENDING in job:
            return CIVerdict.PENDING
        # A draft run's skip beside the ready run's pass on the same head is a pass.
        if RunState.SKIPPED in job and RunState.PASS not in job:
            if built and name in CI_BUILD_READER_JOBS:
                continue
            skipped += 1
    if not skipped:
        return CIVerdict.PASS
    # The proven path skips EVERY dependent: a lone skip beside a success is not a state the
    # workflow produces.
    if prove == {RunState.PASS} and skipped == len(CI_GATE_NEEDS_JOBS):
        return CIVerdict.PASS
    return CIVerdict.PENDING


def cancellation_suspects(check_runs: list[CheckRun]) -> set[int | None]:
    """The check-suite ids of the failed gates that a cancelled run may explain.

    A suspect gate concluded `failure`, its own suite holds a cancelled need, and no need in
    that suite failed outright. The last clause keeps fail-fast red: one pytest shard fails and
    the matrix cancels its siblings. A suspect is not yet excused. A job past its
    `timeout-minutes` also reads `cancelled`, so only the suite's own `cancelled` conclusion,
    which the check-suites API carries and a check-run does not, confirms the run was cancelled.
    `ci_verdict` reads it through its `read_suites` argument.
    """
    suspects = set()
    for gate in check_runs:
        if (
            gate.name != CI_GATE_NAME
            or gate.status != "completed"
            or gate.conclusion != "failure"
        ):
            continue
        needs = [
            r
            for r in check_runs
            if r.name in CI_GATE_NEEDS_JOBS and r.suite_id == gate.suite_id
        ]
        if any(r.conclusion == "cancelled" for r in needs) and not any(
            r.state is RunState.FAIL for r in needs
        ):
            suspects.add(gate.suite_id)
    return suspects


def gates_failed_by_cancellation(
    check_runs: list[CheckRun], read_suites: Callable[[], list[CheckSuite]]
) -> set[int | None]:
    """The check-suite ids of the gates that failed only because their own run was cancelled.

    Such a gate is a `cancellation_suspects` gate whose suite `read_suites()` reports
    `cancelled`, and it says nothing about the commit. `read_suites` is called only when a
    suspect exists, so an ordinary head costs no check-suites read.

    Raises:
        OSError, ValueError: `read_suites` failed.
    """
    suspects = cancellation_suspects(check_runs)
    if not suspects:
        return set()
    return {s.id for s in read_suites() if s.cancelled} & suspects


def ci_verdict(
    check_runs: list[CheckRun],
    required: frozenset[str] | set[str],
    read_suites: Callable[[], list[CheckSuite]] | None = None,
) -> CIVerdict:
    """Reduce GitHub's check-runs for ONE commit to PASS / PENDING / FAIL.

    `required` is the set of check-run NAMES that must be green — the same strings GitHub reports
    as branch-protection contexts (`prek (lint + validate + tests + secrets)`).

    A name can carry SEVERAL runs (a re-run, or the same workflow triggered by both `push` and
    `pull_request`), so each name is reduced over all of its runs and the worst outcome wins: any
    outright failure makes the whole verdict `fail`, and a name that is missing, still running, or
    has only no-verdict conclusions holds the verdict at `pending`. A no-verdict run beside a
    run of its name that passed or failed in another suite is left out
    (`_without_superseded_no_verdicts`). Pending is the safe direction —
    the caller defers the tick and retries in 30 minutes.

    The gate job's own name is the exception to "missing or still running is pending": while it
    has not concluded, `jobs_verdict` decides from the jobs it aggregates. A skipped gate
    has not concluded either: only a draft PR's run skips it. Nor has a gate that failed
    only because its own run was cancelled (`gates_failed_by_cancellation`). A suites read
    that fails is `pending`. A caller that passes no reader keeps such a gate red.

    Raises:
        ValueError: `required` is empty. Every commit would grade green against it.
    """
    if not required:
        raise ValueError(
            "no required CI contexts: an empty set would grade every commit green"
        )
    cancelled = set()
    if read_suites:
        try:
            cancelled = gates_failed_by_cancellation(check_runs, read_suites)
        except OSError, ValueError:
            return CIVerdict.PENDING
    # After the read above: a failed gate is excused by its own suite's cancelled needs.
    check_runs = _without_superseded_no_verdicts(check_runs)
    states: dict[str, set[CIVerdict]] = {}
    for run in check_runs:
        if run.name not in required:
            continue
        # The gate skips only on a draft PR, which tested nothing; its gate is left out so the jobs
        # decide: pending.
        if run.name == CI_GATE_NAME and run.conclusion == "skipped":
            continue
        if run.name == CI_GATE_NAME and run.suite_id in cancelled:
            continue
        if run.passed:
            state = CIVerdict.PASS
        elif run.state is RunState.PENDING:
            state = CIVerdict.PENDING
        else:
            state = CIVerdict.FAIL
        states.setdefault(run.name, set()).add(state)
    gate = states.get(CI_GATE_NAME, {CIVerdict.PENDING})
    if (
        CI_GATE_NAME in required
        and CIVerdict.FAIL not in gate
        and CIVerdict.PENDING in gate
    ):
        states[CI_GATE_NAME] = {jobs_verdict(check_runs)}
    if any(CIVerdict.FAIL in s for s in states.values()):
        return CIVerdict.FAIL
    # A name with no runs at all is a freshly-pushed SHA whose workflow hasn't registered yet.
    if any(
        CIVerdict.PENDING in states.get(name, {CIVerdict.PENDING}) for name in required
    ):
        return CIVerdict.PENDING
    return CIVerdict.PASS


def ci_walk_candidates(
    rev_list: list[str], hold_sha: str | None, max_walk: int
) -> list[tuple[int, str]]:
    """The ancestors below the tip the gate may spend a CI request on, newest first.

    DECIDED: the gate chooses the NEWEST GREEN ANCESTOR, the walk is bounded, and a red
    ancestor is never chosen. `rev_list` is `git rev-list --first-parent <local>..<origin>`,
    newest first, so every SHA in it is `--ff-only` reachable from `local` and checkout-sync
    can still only fast-forward. The tip is `rev_list[0]` and is NOT offered: its verdict is
    already in hand, and re-querying it would spend a second request on an answer the caller
    has. `max_walk` bounds GitHub requests per tick INCLUDING that one, so a walk of 10 is
    ten requests in the worst case and the gate's share of the 5000/hour token limit stays
    one bounded burst per tick. `hold_sha` is dropped: a SHA a previous deploy failed on is
    not a tree to converge on, whether it arrives as the tip or as an ancestor of one.
    The caller stops at the first `pass`, so a `fail` ancestor is skipped and never chosen.

    Args:
        rev_list: the incoming commits, newest first, tip included.
        hold_sha: the SHA this host refuses to redeploy, or None.
        max_walk: most CI verdicts one tick may fetch, the tip's included. 0 disarms the
            walk, and so does a negative value — clamped here rather than trusted, because
            `rev_list[:-1]` is "everything but the oldest commit", the opposite of a bound.

    Returns:
        `(distance below the tip, sha)` pairs — the distance is what the journal line prints
        as `<n> behind the tip`, and it counts positions in `rev_list` rather than positions
        in this list, so dropping the held SHA does not renumber the rest.
    """
    return [
        (distance, sha)
        for distance, sha in enumerate(rev_list[: max(0, max_walk)])
        if distance > 0 and sha != hold_sha
    ]
