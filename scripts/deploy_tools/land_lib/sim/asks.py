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
        serial_spans: Each recorded serial landing's span from its merge to its verdict.
    """
    if not ask.yielded or ask.merged:
        return False
    if kind is Kind.SERIAL:
        return True
    left = ask.asked + ask.queued + (ask.held or 0.0)
    in_span = any(start <= left < end for start, end in serial_spans)
    return in_span and _serial_lock_steps_out(kind)


def replayed_asks(
    landing: Landing, serial_spans: Sequence[tuple[float, float]]
) -> tuple[Ask, ...]:
    """The asks the replay serves: one that ended in a yield the replay decides joins the next.

    Args:
        serial_spans: Each recorded serial landing's span from its merge to its verdict.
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
