"""The CI jobs the landing replay counts in flight, from its own runs and the window's Actions runs.

`simulator.py` counts them before it gives the `next` grant under a capped policy, as the
landing counts them (`queue_machine.run_jobs`), and `figures.py` takes their peak.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.sim.records import Ask

# The jobs GitHub lists as queued or running for one CI run, by the seconds since it started.
# It is the shape of a run with a host change, the slowest of the full runs measured to shed
# its jobs (docs/archive/landing-speed.md, *A run's jobs in flight*): its second wave of legs starts
# 130 s in. The replay overcounts a lighter run, and undercounts one whose legs run longer.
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
    """One GitHub Actions run outside the turn's batch runs, as GitHub lists it.

    Attributes:
        started: When it started, in epoch seconds.
        ended: When GitHub last updated it, which for a finished run is when it finished.
        ci: Whether it is a run of the CI workflow, whose jobs `RUN_JOBS` counts. A run of any
            other workflow keeps one job in flight.
    """

    started: float
    ended: float
    ci: bool


def jobs_at(
    runs: Sequence[tuple[float, float]], now: float, counted: bool = False
) -> int:
    """The jobs the `runs` in flight at `now` keep queued or running, by `RUN_JOBS`.

    Args:
        counted: Whether to count each run as the landing counts it before it starts a run
            under the `next` grant (`queue_machine.run_jobs`): a run that may still create
            jobs as its peak.
    """
    jobs = 0
    for start, end in runs:
        if start <= now < end:
            age = now - start
            listed = _listed(age)
            jobs += queue_machine.run_jobs(age, listed) if counted else listed
    return jobs


def outside_turn(
    actions: Sequence[ActionsRun], asks: Sequence[Ask]
) -> tuple[ActionsRun, ...]:
    """The `actions` but the CI run of each ask's recorded run in the turn.

    A holder's run starts within `_RUN_START_S` of its move into Testing. A batch's run is
    on a branch the `actions` leave out, so a CI run of another PR that starts that close
    to a batch holder's Testing is dropped in its place.
    """
    kept = list(actions)
    for ask in asks:
        if not ask.testing:
            continue
        tested = ask.asked + ask.queued + ask.lead
        near = [r for r in kept if r.ci and abs(r.started - tested) <= _RUN_START_S]
        if near:
            kept.remove(min(near, key=lambda r: abs(r.started - tested)))
    return tuple(kept)


def _listed(age: float) -> int:
    return next(n for since, n in reversed(RUN_JOBS) if age >= since)


def actions_jobs(actions: Sequence[ActionsRun], now: float) -> int:
    """The jobs the landing counts for the `actions` in flight at `now`, before a `next` grant.

    It counts every workflow's run, as `next_grant.jobs_in_flight` does, by
    `queue_machine.run_jobs`: a run younger than `queue_machine.RUN_FANOUT_S` as a peak.
    """
    jobs = 0
    for run in actions:
        if run.started <= now < run.ended:
            age = now - run.started
            jobs += queue_machine.run_jobs(age, _listed(age) if run.ci else 1)
    return jobs
