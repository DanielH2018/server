"""The CI jobs the landing replay counts in flight, from its own runs and the window's Actions runs.

`simulator.py` counts them before it gives the `next` grant under a capped policy, as the
landing counts them (`queue_machine.run_jobs`), and `figures.py` takes their peak. A run the
replay starts counts by `RUN_JOBS`. A recorded run counts by its own jobs when GitHub listed
them (`ActionsRun.job_spans`), and by `RUN_JOBS` otherwise.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.sim.records import Ask

# The jobs GitHub lists as queued or running for one CI run, by the seconds since it started.
# It is the shape of a run with a host change, the slowest of the full runs measured to shed
# its jobs (docs/archive/landing-speed.md, *A run's jobs in flight*): its second wave of legs starts
# 130 s in. It overcounts a lighter run, and undercounts one whose legs run longer, such as a
# leg that hangs until the run is cancelled.
RUN_JOBS = (
    (0, 9),
    (10, 13),
    (60, 11),
    (90, 9),
    (130, queue_machine.RUN_PEAK_JOBS),
    (180, 12),
    (200, 8),
    (220, 5),
    (260, 2),
)
# How far a lone holder's CI run starts from its recorded move into Testing.
_RUN_START_S = 5.0


@dataclass(frozen=True)
class ActionsRun:
    """One GitHub Actions run, as GitHub lists it or as the replay starts it.

    Attributes:
        started: When it started, in epoch seconds.
        ended: When GitHub last updated it, which for a finished run is when it finished.
        ci: Whether it is a run of the CI workflow, whose jobs `job_spans` or `RUN_JOBS`
            counts. A run of any other workflow keeps one job in flight.
        job_spans: When each of its jobs was created and finished, in epoch seconds, as
            GitHub listed them. Empty for a run whose jobs were not read, which counts by
            `RUN_JOBS`.
    """

    started: float
    ended: float
    ci: bool
    job_spans: tuple[tuple[float, float], ...] = ()

    def moved(self, start: float, length: float) -> "ActionsRun":
        """The run with the same jobs, started at `start` and stopped `length` later."""
        shift = start - self.started
        end = start + length
        spans = tuple(
            (created + shift, min(done + shift, end))
            for created, done in self.job_spans
        )
        return ActionsRun(start, end, self.ci, spans)


def replayed(recorded: ActionsRun | None, start: float, length: float) -> ActionsRun:
    """A CI run the replay starts at `start` for `length`, with the `recorded` run's jobs if any.

    A run with no recorded run counts by `RUN_JOBS`.
    """
    if recorded is None:
        return ActionsRun(start, start + length, ci=True)
    return recorded.moved(start, length)


def jobs_at(runs: Sequence[tuple[float, float]], now: float) -> int:
    """The jobs the `runs` in flight at `now` keep queued or running, by `RUN_JOBS`."""
    return sum(_listed(now - start) for start, end in runs if start <= now < end)


def in_turn(
    actions: Sequence[ActionsRun], asks: Sequence[Ask]
) -> tuple[tuple[ActionsRun, ...], dict[float, ActionsRun]]:
    """The `actions` outside the turn, and the recorded CI run of each ask that ran one in it.

    A holder's run starts within `_RUN_START_S` of its move into Testing: a run of its PR's
    branch when it holds the turn alone, and a run of a batch's branch when it stacked
    drafts. The replay starts each such run itself. Any other run counts outside the turn,
    such as a run a holder started after its batch went red. A rerun the replay starts
    itself counts by `RUN_JOBS` beside it, so a rerun that both the record and the replay
    hold counts twice.

    Returns:
        The runs outside the turn, and each ask's recorded run keyed by `Ask.tested`.
    """
    outside = list(actions)
    recorded = {}
    for ask in asks:
        if not ask.testing:
            continue
        near = [
            r for r in outside if r.ci and abs(r.started - ask.tested) <= _RUN_START_S
        ]
        if near:
            run = min(near, key=lambda r: abs(r.started - ask.tested))
            outside.remove(run)
            recorded[ask.tested] = run
    return tuple(outside), recorded


def _listed(age: float) -> int:
    return next(n for since, n in reversed(RUN_JOBS) if age >= since)


def _unfinished(run: ActionsRun, now: float) -> int:
    if not run.ci:
        return 1
    if not run.job_spans:
        return _listed(now - run.started)
    return sum(1 for created, done in run.job_spans if created <= now < done)


def actions_jobs(actions: Sequence[ActionsRun], now: float) -> int:
    """The jobs the landing counts for the `actions` in flight at `now`, before a `next` grant.

    It counts every workflow's run, as `next_grant.jobs_in_flight` does, by
    `queue_machine.run_jobs`: a run younger than `queue_machine.RUN_FANOUT_S` as a peak, and
    an older one as the jobs its `job_spans` hold open at `now`.
    """
    jobs = 0
    for run in actions:
        if run.started <= now < run.ended:
            jobs += queue_machine.run_jobs(now - run.started, _unfinished(run, now))
    return jobs
