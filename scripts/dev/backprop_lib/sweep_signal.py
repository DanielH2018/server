"""The sweep signal: a test failure that recurs on the nightly sweep.

It reads the last week of `pytest-sweep.yml` runs on master. pytest's `--github-report` turns
each failing test into a check-run annotation whose title is the test's node id and whose path
and line are where its assertion raised, so a failed run's annotations name its failures
without reading a log. Failures group by the file where they raised, so several tests that fail
in one shared helper are one gap. Only the runs after the newest green run count, so a fixed
file drops out on its first green night. A file that failures raised in on at least
NIGHT_BUDGET of those nights is a gap, cited at that file. A night's verdict is the `sweep`
job's, so a failed run whose `checks` job alone went red reads as green. A cancelled run or
`sweep` job has no verdict and is not read. A failed `sweep` job whose annotations name no
test still counts, against the workflow, so a sweep that breaks before pytest is not read as
clean.

`scripts/dev/scheduled_report.py` reports each red sweep on the day it happens. This signal
reports a test that keeps failing, which that issue does not track.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from lib.gh import gh_json
from lib.json_types import JsonValue, as_object, as_object_list

REPO_SLUG = "DanielH2018/server"
WORKFLOW = ".github/workflows/pytest-sweep.yml"
# The `name:` of the workflow's `sweep` job, the one that runs the tests.
SWEEP_JOB = "every test module (nightly sweep)"
WINDOW_DAYS = 7
# Nights in WINDOW_DAYS one test file fails on before it is a gap.
NIGHT_BUDGET = 2
SCOPE = "pytest-sweep"
UNATTRIBUTED = "unattributed-failure"
WHAT = "file(s) failing the nightly sweep past their weekly budget, last 7d"


class Unreadable(Exception):
    """The sweep's runs or annotations could not be read, or no run completed in the window."""


@dataclass(frozen=True)
class Failure:
    """One failing test in one run: its node id, and where its assertion raised."""

    node: str
    path: str
    line: int
    message: str

    @property
    def raised_in(self) -> str:
        """The file the assertion raised in, else the test's own file."""
        return self.path or self.node.split("::", 1)[0]


@dataclass(frozen=True)
class SweepRun:
    """One completed sweep run on master.

    Attributes:
        run_id: the Actions run id.
        created_s: epoch seconds it started.
        failed: whether it concluded failure.
        failures: the failing tests its annotations name.
    """

    run_id: int
    created_s: float
    failed: bool
    failures: tuple[Failure, ...]


def _since_green(runs: list[SweepRun], now: float) -> list[SweepRun]:
    """The window's runs newer than its newest green run, or all of them with none green."""
    window = [r for r in runs if now - r.created_s <= WINDOW_DAYS * 86400]
    green = max((r.created_s for r in window if not r.failed), default=float("-inf"))
    return [r for r in window if r.created_s > green]


def find_gaps(runs: list[SweepRun], now: float) -> list[Gap]:
    """The test files that failed on NIGHT_BUDGET nights since the newest green run. Pure."""
    counted = _since_green(runs, now)
    recent = [r for r in counted if r.failed]
    by_file: dict[str, list[tuple[SweepRun, Failure]]] = {}
    for run in recent:
        if not run.failures:
            by_file.setdefault(UNATTRIBUTED, []).append((run, Failure("", "", 0, "")))
            continue
        for raised_in in sorted({f.raised_in for f in run.failures}):
            first = next(f for f in run.failures if f.raised_in == raised_in)
            by_file.setdefault(raised_in, []).append((run, first))
    gaps = []
    for test_file, hits in by_file.items():
        if len(hits) < NIGHT_BUDGET:
            continue
        hits.sort(key=lambda h: h[0].created_s, reverse=True)
        unattributed = test_file == UNATTRIBUTED
        gaps.append(
            Gap(
                name=test_file,
                scope=SCOPE,
                suffix=register.TITLE_SUFFIXES["sweep"],
                starts=tuple(run.created_s for run, _ in hits),
                budget=NIGHT_BUDGET,
                severity="medium" if len(hits) == len(recent) else "low",
                detail=_detail(test_file, hits, len(counted), now),
                cite=WORKFLOW if unattributed else test_file,
                verify=f"`backprop.py sweep` no longer lists {test_file}",
                domain="cicd",
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name))
    return gaps


def _detail(
    test_file: str,
    hits: list[tuple[SweepRun, Failure]],
    counted: int,
    now: float,
) -> str:
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    if test_file == UNATTRIBUTED:
        head = (
            f"{len(hits)} nightly sweep runs failed since the last green run, in the "
            f"{WINDOW_DAYS} days to {until} UTC, "
            "with no failing test in their annotations, so they broke before or outside "
            "pytest. Its budget is "
            f"{NIGHT_BUDGET} nights."
        )
    else:
        head = (
            f"Tests failed in `{test_file}` on {len(hits)} of the nightly sweep's "
            f"{counted} runs since the last green run, in the {WINDOW_DAYS} days to {until} "
            "UTC. Its budget is "
            f"{NIGHT_BUDGET} nights."
        )
    rows = [
        f"- [run {run.run_id}](https://github.com/{REPO_SLUG}/actions/runs/{run.run_id}), "
        f"{datetime.fromtimestamp(run.created_s, UTC).strftime('%m-%d')}"
        + (f": `{f.node}` at `{f.path}:{f.line}`: {f.message[:140]}" if f.node else "")
        for run, f in hits
    ]
    return "\n".join(
        [
            head,
            "",
            *rows,
            "",
            "To read a run's failures, run `ghread run failures <run-id>`. The sweep "
            "randomises test order, so a test that fails on some nights and not others may "
            "depend on another test's state.",
        ]
    )


def _api(path: str) -> JsonValue:
    try:
        return gh_json("api", path)
    except Exception as e:
        raise Unreadable(f"gh api {path}: {str(e)[-200:]}") from e


def _sweep_job(
    run_id: int, api: Callable[[str], JsonValue]
) -> tuple[str, tuple[Failure, ...]]:
    """A failed run's `sweep` job conclusion, and the failing tests its annotations name.

    A run whose jobs list holds no `sweep` job broke before it, so it reads as `failure`.
    """
    jobs = api(f"repos/{REPO_SLUG}/actions/runs/{run_id}/jobs")
    rows = as_object_list(as_object(jobs, "jobs").get("jobs", []), "jobs")
    sweep = next((j for j in rows if j.get("name") == SWEEP_JOB), None)
    if sweep is None:
        return "failure", ()
    conclusion = str(sweep.get("conclusion"))
    return conclusion, _failures(sweep, api) if conclusion == "failure" else ()


def _failures(
    job: dict[str, JsonValue], api: Callable[[str], JsonValue]
) -> tuple[Failure, ...]:
    notes = api(f"repos/{REPO_SLUG}/check-runs/{job['id']}/annotations?per_page=100")
    out = []
    for a in as_object_list(notes or [], "annotations"):
        title = str(a.get("title") or "")
        if a.get("annotation_level") == "failure" and "::" in title:
            message = str(a.get("message") or "")
            out.append(
                Failure(
                    title,
                    str(a.get("path", "")),
                    int(str(a.get("start_line") or 0)),
                    message.splitlines()[0] if message else "",
                )
            )
    return tuple(out)


def read_runs(now: float, api: Callable[[str], JsonValue] = _api) -> list[SweepRun]:
    """The completed sweep runs on master in the window, each failed one with its failures."""
    doc = api(
        f"repos/{REPO_SLUG}/actions/workflows/pytest-sweep.yml/runs"
        "?branch=master&status=completed&per_page=20"
    )
    runs = []
    for r in as_object_list(as_object(doc, "runs").get("workflow_runs", []), "runs"):
        created = datetime.fromisoformat(str(r["created_at"])).timestamp()
        conclusion = r.get("conclusion")
        if now - created > WINDOW_DAYS * 86400 or conclusion not in (
            "success",
            "failure",
        ):
            continue
        run_id = int(str(r["id"]))
        failures: tuple[Failure, ...] = ()
        if conclusion == "failure":
            conclusion, failures = _sweep_job(run_id, api)
            if conclusion not in ("success", "failure"):
                continue
        runs.append(SweepRun(run_id, created, conclusion == "failure", failures))
    if not runs:
        raise Unreadable(f"no completed {WORKFLOW} run on master in {WINDOW_DAYS}d")
    return runs


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's test files that keep failing the nightly sweep."""
    return register.settle("sweep", find_gaps(read_runs(now), now), budget)
