"""The asks of a recorded landing that the replay serves, and the yields it decides itself.

The replay asks `queue_machine.schedule` for a yield the serial lock decides, so an ask that
ended in such a yield joins the ask after it rather than replaying as a gap. `simulator.py`
serves the asks `replayed_asks` returns.
"""

from collections.abc import Sequence
from dataclasses import replace

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    OUT_OF_TURN,
    Asks,
    Barred,
    Kind,
    Place,
    QueueState,
    SerialLock,
)
from deploy_tools.land_lib.sim.records import Ask, Landing


def _serial_lock_steps_out(kind: Kind) -> bool:
    """Whether `schedule` bars a merge of `kind`, out of the turn, while a serial landing runs."""
    queue = QueueState(
        Place("", kind=kind),
        Asks.MERGE,
        places=(),
        hold="",
        in_window=False,
        first_budget_left=0,
        serial_lock=SerialLock.ANOTHERS,
    )
    [grant] = queue_machine.schedule(queue)
    return isinstance(grant, Barred) and grant.clears in OUT_OF_TURN


def _replays_yield(
    kind: Kind, ask: Ask, serial_spans: Sequence[tuple[float, float]]
) -> bool:
    """Whether `ask` ended in a yield the replay decides itself, rather than replays as a gap.

    Args:
        serial_spans: Each recorded serial landing's span past its merge.
    """
    if not ask.yielded or ask.merged:
        return False
    if kind is Kind.SERIAL:
        return True
    left = ask.asked + ask.queued + (ask.held or 0.0)
    in_span = any(start <= left < end for start, end in serial_spans)
    return in_span and _serial_lock_steps_out(kind)


def green_runs(landings: Sequence[Landing]) -> frozenset[float]:
    """The asks whose record shows their batch's run green, each keyed by its `Ask.tested`.

    Each such ask merged a member in Merged. A member its holder merges moves from Queued
    into Merged, an ask that never held the turn and never went on without it. Its process
    records the move at its first poll after the holder's answer, so the move falls in the
    holder's time in Merged or at most one of the member's polls past it. A member asked
    before its holder took the turn, which stacked it. A move inside one holder's time in
    Merged is that holder's; any other goes to the last holder whose time it follows.
    """
    holders = [
        (a.asked + a.queued, a.asked + a.queued + a.held, a.merging_members, a.tested)
        for la in landings
        for a in la.asks
        if a.held is not None and a.merging_members
    ]
    green = set()
    for la in landings:
        for a in la.asks:
            if not a.merged or a.past_wait is not None:
                continue
            at = a.asked + a.queued
            near = [
                (at - merged <= merging, merged, tested)
                for taken, merged, merging, tested in holders
                if a.asked < taken and 0 <= at - merged <= merging + la.poll_s
            ]
            if near:
                green.add(max(near)[2])
    return frozenset(green)


def replayed_asks(
    landing: Landing, serial_spans: Sequence[tuple[float, float]]
) -> tuple[Ask, ...]:
    """The asks the replay serves: one that ended in a yield the replay decides joins the next.

    Args:
        serial_spans: Each recorded serial landing's span past its merge.
    """
    asks, first = [], None
    last = len(landing.asks) - 1
    for at, ask in enumerate(landing.asks):
        if at < last and _replays_yield(landing.kind, ask, serial_spans):
            first = first or ask
            continue
        if first:
            ask, first = replace(ask, gap=first.gap), None
        asks.append(ask)
    return tuple(asks)
