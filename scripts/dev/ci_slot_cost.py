#!/usr/bin/env python3
"""What a CI run cost the runner pool: slot-seconds, queue waits and the pytest legs' setup.

Run: uv run python scripts/dev/ci_slot_cost.py RUN_ID [RUN_ID ...]
     uv run python scripts/dev/ci_slot_cost.py --recent 20   # newest green master runs
     uv run python scripts/dev/ci_slot_cost.py --recent 20 --pull-requests
     uv run python scripts/dev/ci_slot_cost.py --chain RUN_ID [RUN_ID ...]   # any workflow's

WHY. The account runs at most 20 hosted jobs at once, and a full sweep of ci.yml asks for 25.
One run's wall in isolation therefore misses what an extra job costs: every job holds a runner
slot for its whole duration, setup included, and every other run queued behind the pool waits
for that slot. The shard counts in ci.yml are chosen on the two numbers this prints,
and the per-leg setup it prints is what a cut to the setup steps is measured by.

For each run it prints:

- the slot-seconds, summed over every job that ran, then per job family (the name before
  ` (`, so the `pytest (shard N)` legs are one `pytest` row);
- the queue wait at p50 and p90 over the run's jobs, and each family's median wait;
- the median time a pytest leg spent outside `Run the test suite`, and that time per step,
  with the time no step covers as its own line: the runner holds the job for a few seconds
  before `Set up job` starts and after `Complete job` ends;
- how many pytest legs ran empty, and the slot-seconds they held.

A job's queue wait is `started_at - created_at`. GitHub creates a job's record when the jobs
it `needs` have finished, not when the run starts, so `created_at` already marks the moment
it became ready (every `host_packages_bootstrap` leg is created when `host_packages_build`
completes). A skipped job never held a runner and is left
out. A re-run attempt carries over the jobs it did not re-run: they keep their first attempt's
`started_at` but read the re-run's `created_at`, so they start before they were created. Their
slot-seconds count and their waits are left out.

`--recent N` reads the newest N green `push` runs on master that ran at least one pytest leg,
then prints one line per run and a pooled block over all of them; `--all` prints each run's
full block instead of its line. `--pull-requests` reads green `pull_request` runs instead.

`--chain` prints how long the runs took, not what they cost: for each job family, the median
seconds from the run's first job being created to the family's first start and last end, and
how many runs it was critical in. The critical jobs are the last one to end, the one it waited
for, and so on back to the start, so a cut to any other family saves no time. It reads any
workflow's runs, `promote.yml`'s included. A finished run's jobs never change, so the same
RUN_IDs always print the same numbers.

AN EMPTY LEG is one whose `Run the test suite` step concluded `skipped`: the selection packed
nothing into it, so it ran the checkout, the setup and the select step, then ended green. The
API stamps a skipped step with equal start and end times, so its span counts in no leg's setup.
A run starts only the legs `pytest_plan` planned, so its one empty leg is the leg a selection
of no modules still starts. A run whose plan failed starts every leg, and its spare legs run
empty.
"""

import re
import statistics
import subprocess
import sys as _sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime


from lib.cli_help import ArgumentParser, answer_help
from lib.gh import gh_json
from lib.json_types import (
    JsonObject,
    JsonValue,
    as_object,
    as_object_list,
    text_or,
)

CI_WORKFLOW = "ci.yml"
CI_BRANCH = "master"
PYTEST_PREFIX = "pytest (shard"
SUITE_STEP = "Run the test suite"
NO_STEP = "(no step: runner start and teardown)"
# A push whose tree a landing already proved skips every leg, so most recent runs ran no pytest and
# the window has to be wide.
RUN_WINDOW = 200

_ACTION_SHA = re.compile(r"@[0-9a-f]{40}\b")


def _epoch(iso: str) -> float | None:
    return datetime.fromisoformat(iso).timestamp() if iso else None


@dataclass(frozen=True)
class Step:
    """One step of a job, as the Actions jobs API lists it.

    Attributes:
        name: the step's name with any action's pinned SHA cut out, so one action pinned at
            two SHAs reads as one step.
        conclusion: `success`, `skipped` and the rest; "" while the step has not finished.
        started: epoch seconds; None before the step starts.
        finished: epoch seconds; None before the step ends.
    """

    name: str
    conclusion: str
    started: float | None
    finished: float | None

    @classmethod
    def from_row(cls, row: JsonObject) -> Step:
        """One entry of a job's `steps`; a missing field reads as "" or None."""
        return cls(
            name=_ACTION_SHA.sub("", text_or(row.get("name"))),
            conclusion=text_or(row.get("conclusion")),
            started=_epoch(text_or(row.get("started_at"))),
            finished=_epoch(text_or(row.get("completed_at"))),
        )

    @property
    def skipped(self) -> bool:
        return self.conclusion == "skipped"


@dataclass(frozen=True)
class Job:
    """One job of a CI run, as the Actions jobs API lists it.

    Attributes:
        name: the job's name, such as `pytest (shard 3)`.
        conclusion: `success`, `skipped` and the rest; "" while the job has not finished.
        created: epoch seconds GitHub created the job's record, once the jobs it needs ended.
        started: epoch seconds a runner took the job.
        completed: epoch seconds the job ended.
        steps: the job's steps in order.
    """

    name: str
    conclusion: str
    created: float | None
    started: float | None
    completed: float | None
    steps: tuple[Step, ...]

    @classmethod
    def from_row(cls, row: JsonObject) -> Job:
        """One entry of the jobs response's `jobs`; a missing field reads as "" or None.

        Raises:
            ValueError: `steps` is present but not a list of objects.
        """
        return cls(
            name=text_or(row.get("name")),
            conclusion=text_or(row.get("conclusion")),
            created=_epoch(text_or(row.get("created_at"))),
            started=_epoch(text_or(row.get("started_at"))),
            completed=_epoch(text_or(row.get("completed_at"))),
            steps=tuple(
                Step.from_row(step)
                for step in as_object_list(row.get("steps"), f"{row.get('name')} steps")
            ),
        )

    @property
    def skipped(self) -> bool:
        return self.conclusion == "skipped"


@dataclass(frozen=True)
class Span:
    """A job that held a runner: it started and finished, and was not skipped.

    Attributes:
        name: the job's name.
        conclusion: the job's conclusion.
        queued: epoch seconds the job was created.
        started: epoch seconds a runner took it.
        finished: epoch seconds it ended, never before `started`.
        steps: the job's steps.
    """

    name: str
    conclusion: str
    queued: float
    started: float
    finished: float
    steps: tuple[Step, ...]

    @property
    def family(self) -> str:
        """The name before ` (`, so every `pytest (shard N)` leg is one `pytest` family."""
        return self.name.split(" (", 1)[0]

    @property
    def slot_s(self) -> float:
        return self.finished - self.started

    @property
    def is_pytest_leg(self) -> bool:
        return self.name.startswith(PYTEST_PREFIX)


@dataclass(frozen=True)
class JobTimes:
    """One run's longest runner wait and its span, in minutes; None when no job ran."""

    ci_queue_min: float | None = None
    ci_wall_min: float | None = None


@dataclass(frozen=True)
class FamilyCost:
    """One job family's figures; over several runs each is the median of the runs'.

    Attributes:
        jobs: how many of the family's jobs held a runner.
        slot_s: the seconds they held runners for.
        wait_median_s: their median queue wait; None when every one was carried over.
    """

    jobs: float
    slot_s: float
    wait_median_s: float | None


@dataclass(frozen=True)
class RunCost:
    """What one CI run cost the runner pool.

    Attributes:
        jobs: how many jobs held a runner.
        slot_s: the seconds they held runners for.
        waits: each job's queue wait, carried-over jobs left out.
        families: the figures per job family.
        leg_outside_s: each pytest leg's seconds outside `SUITE_STEP`.
        leg_steps: each such leg's seconds per other step, with a `NO_STEP` entry.
        empty_legs_s: the slot-seconds of each empty pytest leg.
    """

    jobs: int
    slot_s: float
    waits: list[float]
    families: dict[str, FamilyCost]
    leg_outside_s: list[float]
    leg_steps: list[dict[str, float]]
    empty_legs_s: list[float]


def job_spans(jobs: list[Job]) -> list[Span]:
    """The jobs that held a runner.

    A skipped job is left out: the API stamps it as finishing before it started. So is a job
    missing a timestamp.
    """
    spans = []
    for job in jobs:
        queued, started, finished = job.created, job.started, job.completed
        if job.skipped:
            continue
        if queued is None or started is None or finished is None or finished < started:
            continue
        spans.append(
            Span(job.name, job.conclusion, queued, started, finished, job.steps)
        )
    return spans


def job_times(jobs: list[Job]) -> JobTimes:
    """One run's longest runner wait and its span, in minutes, from its jobs' timestamps."""
    spans = job_spans(jobs)
    if not spans:
        return JobTimes()
    return JobTimes(
        ci_queue_min=round(max(s.started - s.queued for s in spans) / 60, 1),
        ci_wall_min=round(
            (max(s.finished for s in spans) - min(s.queued for s in spans)) / 60, 1
        ),
    )


@dataclass(frozen=True)
class Place:
    """Where one job family sits in a run's wall time, over several runs.

    Attributes:
        runs: how many of the runs it ran in.
        start_s: the median seconds from the run's first job being created to its first start.
        end_s: the median seconds from there to the end of its last job.
        critical: how many of the runs `critical_path` holds one of its jobs in.
    """

    runs: int
    start_s: float
    end_s: float
    critical: int


def critical_path(spans: list[Span]) -> list[Span]:
    """The jobs that set a run's wall time, last first.

    GitHub creates a job once the jobs it needs have ended, so the job a span waited for is the
    last one to end by the span's creation. Another job that ends in that same second or two can
    be named in its place.
    """
    path: list[Span] = []
    waiting = spans
    while waiting:
        path.append(max(waiting, key=lambda s: (s.finished, s.name)))
        waiting = [
            s for s in waiting if s is not path[-1] and s.finished <= path[-1].queued
        ]
    return path


def chain(runs: Sequence[list[Job]]) -> dict[str, Place]:
    """Each job family's place in `runs`. A run in which no job held a runner counts for nothing."""
    starts: dict[str, list[float]] = {}
    ends: dict[str, list[float]] = {}
    critical: list[str] = []
    for jobs in runs:
        spans = job_spans(jobs)
        if not spans:
            continue
        began = min(s.queued for s in spans)
        for family in {s.family for s in spans}:
            members = [s for s in spans if s.family == family]
            starts.setdefault(family, []).append(
                min(s.started for s in members) - began
            )
            ends.setdefault(family, []).append(max(s.finished for s in members) - began)
        critical += {s.family for s in critical_path(spans)}
    return {
        family: Place(
            runs=len(starts[family]),
            start_s=statistics.median(starts[family]),
            end_s=statistics.median(ends[family]),
            critical=critical.count(family),
        )
        for family in starts
    }


def render_chain(runs: Sequence[list[Job]]) -> str:
    """The runs' median and p90 wall time, then one line per job family in order of its end."""
    walls = [
        max(s.finished for s in spans) - min(s.queued for s in spans)
        for jobs in runs
        if (spans := job_spans(jobs))
    ]
    if not walls:
        return "no job held a runner"
    rows = sorted(chain(runs).items(), key=lambda kv: (kv[1].end_s, kv[0]))
    return "\n".join(
        [
            f"{len(walls)} run(s): wall median {statistics.median(walls):.0f}s, "
            f"p90 {p90(walls):.0f}s"
        ]
        + [
            f"  starts {place.start_s:5.0f}s  ends {place.end_s:5.0f}s  "
            f"critical in {place.critical} of {place.runs}  {family}"
            for family, place in rows
        ]
    )


def p90(values: list[float]) -> float:
    """The 90th percentile by linear interpolation between the closest ranks."""
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=10, method="inclusive")[-1]


def leg_is_empty(span: Span) -> bool:
    """Whether a pytest leg skipped its suite step because its selection held no module.

    A failed leg whose earlier step failed also skips its suite step, so it is not empty.
    """
    return span.conclusion == "success" and any(
        step.name == SUITE_STEP and step.skipped for step in span.steps
    )


def leg_setup(span: Span) -> tuple[float, dict[str, float]] | None:
    """A pytest leg's seconds outside `Run the test suite`, and each other step's seconds.

    The step seconds carry a `NO_STEP` entry for the part of the leg's span no step covers.
    Returns None for a leg whose suite step never ran or was skipped, since it measured no
    setup.
    """
    suite, steps = None, {}
    for step in span.steps:
        if step.started is None or step.finished is None:
            continue
        if step.name == SUITE_STEP:
            if step.skipped:
                return None
            suite = step.finished - step.started
        else:
            steps[step.name] = steps.get(step.name, 0.0) + step.finished - step.started
    if suite is None:
        return None
    outside = span.slot_s - suite
    steps[NO_STEP] = max(0.0, outside - sum(steps.values()))
    return outside, steps


def _waits(spans: list[Span]) -> list[float]:
    """Queue waits of the spans created before they started, which drops carried-over jobs."""
    return [s.started - s.queued for s in spans if s.started >= s.queued]


def _median_or_none(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def run_cost(jobs: list[Job]) -> RunCost:
    """One run's slot-seconds, queue waits and pytest-leg setup, from its jobs list."""
    spans = job_spans(jobs)
    by_family: dict[str, list[Span]] = {}
    for span in spans:
        by_family.setdefault(span.family, []).append(span)
    pytest_spans = [s for s in spans if s.is_pytest_leg]
    legs = [setup for s in pytest_spans if (setup := leg_setup(s)) is not None]
    return RunCost(
        jobs=len(spans),
        slot_s=sum(s.slot_s for s in spans),
        waits=_waits(spans),
        families={
            family: FamilyCost(
                jobs=len(members),
                slot_s=sum(s.slot_s for s in members),
                wait_median_s=_median_or_none(_waits(members)),
            )
            for family, members in by_family.items()
        },
        leg_outside_s=[outside for outside, _ in legs],
        leg_steps=[steps for _, steps in legs],
        empty_legs_s=[s.slot_s for s in pytest_spans if leg_is_empty(s)],
    )


def _wait_line(waits: list[float]) -> str:
    if not waits:
        return "queue wait: no job ran"
    return f"queue wait p50 {statistics.median(waits):.0f}s, p90 {p90(waits):.0f}s"


def _setup_lines(outside: list[float], steps: list[dict[str, float]]) -> list[str]:
    if not outside:
        return ["pytest legs: none ran the suite"]
    names = {name for leg in steps for name in leg}
    medians = sorted(
        ((statistics.median(leg.get(n, 0.0) for leg in steps), n) for n in names),
        reverse=True,
    )
    return [
        f"pytest legs: {len(outside)}, median {statistics.median(outside):.1f}s outside "
        f"'{SUITE_STEP}'"
    ] + [f"  {seconds:6.1f}s  {name}" for seconds, name in medians if seconds >= 0.5]


def empty_leg_line(costs: list[RunCost]) -> str:
    """How many pytest legs over `costs` ran empty, and the slot-seconds they held."""
    empty = [seconds for c in costs for seconds in c.empty_legs_s]
    if not empty:
        return f"empty pytest legs: none in {len(costs)} run(s)"
    runs = sum(1 for c in costs if c.empty_legs_s)
    return (
        f"empty pytest legs: {len(empty)} in {runs} of {len(costs)} run(s), "
        f"{sum(empty):.0f} slot-seconds"
    )


def head_line(run_id: int, cost: RunCost) -> str:
    """One run's totals on one line."""
    return (
        f"run {run_id}: {cost.jobs} jobs, {cost.slot_s:.0f} slot-seconds, "
        f"{_wait_line(cost.waits)}"
    )


def _wait_cell(wait: float | None) -> str:
    return "   -" if wait is None else f"{wait:4.0f}s"


def _family_lines(families: dict[str, FamilyCost]) -> list[str]:
    return [
        f"  {f.slot_s:6.0f} slot-s  {f.jobs:>2.0f} job(s)  "
        f"median wait {_wait_cell(f.wait_median_s)}  {family}"
        for family, f in sorted(families.items(), key=lambda kv: -kv[1].slot_s)
    ]


def render(run_id: int, cost: RunCost) -> str:
    """The report for one run: totals, one line per family by slot-seconds, the leg setup."""
    return "\n".join(
        [
            head_line(run_id, cost),
            *_family_lines(cost.families),
            *_setup_lines(cost.leg_outside_s, cost.leg_steps),
            empty_leg_line([cost]),
        ]
    )


def _pooled_family(members: list[FamilyCost]) -> FamilyCost:
    waits = [f.wait_median_s for f in members if f.wait_median_s is not None]
    return FamilyCost(
        jobs=statistics.median(f.jobs for f in members),
        slot_s=statistics.median(f.slot_s for f in members),
        wait_median_s=_median_or_none(waits),
    )


def render_pooled(costs: list[RunCost]) -> str:
    """One summary over several runs, each family's figures the median of its runs."""
    waits = [w for c in costs for w in c.waits]
    head = (
        f"{len(costs)} runs: median "
        f"{statistics.median(c.slot_s for c in costs):.0f} slot-seconds, "
        f"{_wait_line(waits)}"
    )
    names = {name for c in costs for name in c.families}
    families = {
        name: _pooled_family([c.families[name] for c in costs if name in c.families])
        for name in names
    }
    outside = [o for c in costs for o in c.leg_outside_s]
    steps = [s for c in costs for s in c.leg_steps]
    return "\n".join(
        [
            head,
            *_family_lines(families),
            *_setup_lines(outside, steps),
            empty_leg_line(costs),
        ]
    )


def _stderr_line(error: subprocess.CalledProcessError) -> str:
    lines = (error.stderr or "").strip().splitlines()
    return lines[-1].strip() if lines else f"gh exited {error.returncode}"


def _fetch[T](
    what: str,
    args: Sequence[str],
    parse: Callable[[JsonValue], T],
    gh_json: Callable[..., JsonValue],
    retry_pause: float,
) -> T:
    """Run `gh_json(*args)` and parse its output, retrying the call once after `retry_pause` seconds.

    Raises:
        RuntimeError: both calls failed; the message names `what` and gh's last stderr line.
        ValueError: `parse` refused the output.
    """
    try:
        try:
            listed = gh_json(*args)
        except subprocess.CalledProcessError:
            time.sleep(retry_pause)
            listed = gh_json(*args)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            f"gh could not read {what}: {_stderr_line(error)}"
        ) from error
    return parse(listed)


def read_jobs(
    run_id: int,
    gh_json: Callable[..., JsonValue] = gh_json,
    retry_pause: float = 5.0,
) -> list[Job]:
    """The jobs of CI run `run_id`, from the Actions jobs API.

    Raises:
        RuntimeError: the fetch failed twice; the message names the run and gh's stderr.
        ValueError: the response is not an object holding a `jobs` list of objects.
    """
    path = f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs?per_page=100"
    listed = _fetch(
        f"the jobs of run {run_id}",
        ("api", path),
        lambda body: as_object_list(
            as_object(body, "the jobs response").get("jobs"), "jobs"
        ),
        gh_json,
        retry_pause,
    )
    return [Job.from_row(row) for row in listed]


def recent_runs(
    count: int,
    pull_requests: bool = False,
    gh_json: Callable[..., JsonValue] = gh_json,
    retry_pause: float = 5.0,
) -> dict[int, list[Job]]:
    """The jobs of the newest `count` green runs that ran a pytest leg.

    Args:
        count: How many runs to return.
        pull_requests: Read `pull_request` runs on any branch, not master's `push` runs.

    Raises:
        RuntimeError: fewer than `count` of the newest `RUN_WINDOW` green runs ran pytest.
    """
    source = (
        "--event pull_request"
        if pull_requests
        else f"--branch {CI_BRANCH} --event push"
    )
    which = "pull-request" if pull_requests else CI_BRANCH
    args = (
        f"run list --workflow {CI_WORKFLOW} {source}"
        f" --status success --limit {RUN_WINDOW} --json databaseId"
    ).split()
    listed = _fetch(
        "the run list",
        args,
        lambda body: [
            int(str(run.get("databaseId")))
            for run in as_object_list(body, "the run list")
        ],
        gh_json,
        retry_pause,
    )
    found: dict[int, list[Job]] = {}
    for run_id in listed:
        if len(found) == count:
            break
        jobs = read_jobs(run_id, gh_json, retry_pause)
        if any(s.is_pytest_leg for s in job_spans(jobs)):
            found[run_id] = jobs
    if len(found) < count:
        raise RuntimeError(
            f"{len(found)} of the newest {len(listed)} green {which} runs ran pytest, "
            f"not the {count} asked for"
        )
    return found


def main(
    argv: list[str] | None = None,
    gh_json: Callable[..., JsonValue] = gh_json,
    retry_pause: float = 5.0,
) -> int:
    answer_help(__doc__, argv)
    parser = ArgumentParser(description="Print what CI runs cost the runner pool")
    parser.add_argument("run_ids", nargs="*", type=int, metavar="RUN_ID")
    parser.add_argument(
        "--all",
        action="store_true",
        help="with several runs, print each run's families and leg setup, not one line each",
    )
    parser.add_argument(
        "--recent",
        type=int,
        metavar="N",
        help="read the newest N green master runs that ran pytest, and pool them",
    )
    parser.add_argument(
        "--pull-requests",
        action="store_true",
        help="with --recent, read green pull-request runs instead of master pushes",
    )
    parser.add_argument(
        "--chain",
        action="store_true",
        help="print where each job family starts and ends in the runs' wall time instead",
    )
    args = parser.parse_args(argv)
    if bool(args.run_ids) == bool(args.recent):
        parser.error("name RUN_IDs or pass --recent N, not both or neither")
    if args.pull_requests and not args.recent:
        parser.error("--pull-requests reads runs for --recent N")
    try:
        runs = (
            recent_runs(args.recent, args.pull_requests, gh_json, retry_pause)
            if args.recent
            else {
                run_id: read_jobs(run_id, gh_json, retry_pause)
                for run_id in args.run_ids
            }
        )
    except RuntimeError as error:
        print(f"ci_slot_cost: {error}", file=_sys.stderr)
        return 1
    if args.chain:
        print(render_chain(list(runs.values())))
        return 0
    costs = {run_id: run_cost(jobs) for run_id, jobs in runs.items()}
    if len(costs) == 1 or args.all:
        print("\n\n".join(render(run_id, cost) for run_id, cost in costs.items()))
    else:
        print("\n".join(head_line(run_id, cost) for run_id, cost in costs.items()))
    if len(costs) > 1:
        print("\n" + render_pooled(list(costs.values())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
