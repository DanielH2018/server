"""The figures that compare replayed policies over one window, and the check of a replay.

`recorded` reads the window as its records show it, and `figures` sums what a `Day`,
recorded or replayed by `simulator.replay`, came to. `check` holds the replay of the policy that ran against the
`turn_wait` the window's ledger lines recorded.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from deploy_tools.land_lib.sim.records import Landing
from deploy_tools.land_lib.sim.jobs import RUN_JOBS, jobs_at
from deploy_tools.land_lib.sim.waiters import counted

# How far the replayed turn wait may fall from the ledger's `turn_wait`, under the policy that
# ran, before the replay reads as not reproducing its window.
TOLERANCE = 0.10


@dataclass(frozen=True)
class Take:
    """One take of the turn: who took it, when it asked, and the drafts it stacked."""

    pr: str
    asked: float
    taken: float
    released: float
    stacked: tuple[str, ...] = ()


@dataclass(frozen=True)
class Day:
    """What a window of landings came to, recorded or replayed.

    Attributes:
        takes: Every take of the turn, in the order taken.
        waits: The turn wait of each landing that asked for the turn, in seconds of whole polls,
            in the order of the landings.
        merged: For each landing that merged its PR, when it first asked for the turn and when
            the PR merged.
        runs: The start and end of each CI run, in the turn and outside it.
    """

    name: str
    takes: tuple[Take, ...]
    waits: tuple[int, ...]
    merged: tuple[tuple[float, float], ...]
    runs: tuple[tuple[float, float], ...]


def peak_jobs(runs: Sequence[tuple[float, float]]) -> int:
    """The most jobs in flight at one moment, which falls where some run's count steps up."""
    steps = (start + since for start, _ in runs for since, _ in RUN_JOBS)
    return max((jobs_at(runs, at) for at in steps), default=0)


def rank(values: list[int], q: float) -> int:
    """The nearest-rank `q` quantile of `values`, 0 for none."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)] if ordered else 0


@dataclass(frozen=True)
class Figures:
    """The figures that compare policies over one window.

    Attributes:
        turn_wait_s: Every landing's turn wait, summed.
        to_merge_p50_s: The median of each merged landing's seconds from its first ask for
            the turn to its merge. A policy that lets a landing take the turn sooner without
            merging it sooner cuts the turn wait and leaves this alone.
        poll_gap_s: The seconds the turn stood free while the landing that took it next
            waited, which a pushed grant removes.
        peak_jobs: The most CI jobs in flight at one moment, each run counted by `RUN_JOBS`.
    """

    policy: str
    turn_wait_s: int
    wait_p50_s: int
    wait_p90_s: int
    wait_max_s: int
    to_merge_p50_s: int
    to_merge_p90_s: int
    merges: int
    merges_per_h: float
    peak_jobs: int
    poll_gap_s: int


@dataclass(frozen=True)
class Check:
    """A replay's turn wait against the ledger's, over the landings whose ledger line has one."""

    landings: int
    replayed_s: int
    ledger_s: int

    @property
    def reproduces(self) -> bool:
        """Whether the replayed wait is within `TOLERANCE` of the ledger's; never over none."""
        within = abs(self.replayed_s - self.ledger_s) <= TOLERANCE * self.ledger_s
        return self.landings > 0 and within


def check(landings: list[Landing], day: Day) -> Check:
    """`day`'s turn wait, replayed from `landings`, against the `turn_wait` their ledger recorded.

    A landing with no ledger value, such as a hand-off logged before a continuation's ledger
    line carried its parent's wait (2026-12-02), counts on neither side, as does a landing
    that started before the window.
    """
    asked = [la for la in landings if la.asks and not la.context]
    pairs = [
        (wait, la.ledger_wait)
        for la, wait in zip(asked, day.waits, strict=True)
        if la.ledger_wait is not None
    ]
    return Check(len(pairs), sum(w for w, _ in pairs), sum(led for _, led in pairs))


def recorded(landings: list[Landing]) -> Day:
    """The window as its records show it, without the landings that started before it."""
    landings = [la for la in landings if not la.context]
    takes, merged, runs = [], [], []
    for landing in landings:
        runs.extend(landing.own_runs)
        for ask in landing.asks:
            taken = ask.asked + ask.queued
            if ask.held is not None:
                released = taken + ask.held + ask.merging_members
                takes.append(Take(landing.pr, ask.asked, taken, released))
                if ask.testing:
                    runs.append((taken + ask.lead, taken + ask.lead + ask.testing))
            if ask.merged:
                merged.append((landing.asks[0].asked, taken + (ask.past_wait or 0.0)))
    return Day(
        "recorded",
        tuple(sorted(takes, key=lambda t: t.taken)),
        tuple(
            sum(counted(a.queued, la.poll_s) for a in la.asks)
            for la in landings
            if la.asks
        ),
        tuple(merged),
        tuple(runs),
    )


def figures(day: Day) -> Figures:
    """What `day` came to, by the figures that compare policies."""
    gaps, free = [], -math.inf
    for take in day.takes:
        gaps.append(max(0.0, take.taken - max(free, take.asked)))
        free = max(free, take.released)
    first = min((t.asked for t in day.takes), default=0.0)
    span_h = (max((m for _, m in day.merged), default=first) - first) / 3600
    waits = list(day.waits)
    to_merge = [int(merged - asked) for asked, merged in day.merged]
    return Figures(
        policy=day.name,
        turn_wait_s=sum(waits),
        wait_p50_s=rank(waits, 0.5),
        wait_p90_s=rank(waits, 0.9),
        wait_max_s=max(waits, default=0),
        to_merge_p50_s=rank(to_merge, 0.5),
        to_merge_p90_s=rank(to_merge, 0.9),
        merges=len(day.merged),
        merges_per_h=round(len(day.merged) / span_h, 2) if span_h > 0 else 0.0,
        peak_jobs=peak_jobs(day.runs),
        poll_gap_s=int(sum(gaps)),
    )
