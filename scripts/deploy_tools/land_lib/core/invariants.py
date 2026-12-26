"""The invariants of `docs/deploy/landing/landing-architecture.md` that the queue's decisions bear on.

Each is a predicate over plain values, and the Hypothesis state machine in
`scripts/deploy_tools/tests/land_merge/test_land_queue_machine.py` checks every one after every
step it drives through `queue_machine.schedule`.
"""

from collections.abc import Collection, Iterable, Sequence

from deploy_tools.land_lib.core.queue_state import FLUX_APPLIES, Kind, Place


def lands_alone(batch: Sequence[str], alone: Collection[str]) -> bool:
    """A batch of more than one PR holds none of a kind in `NO_BATCH`, the holder's included."""
    return len(batch) == 1 or not set(batch) & set(alone)


def window_merges_one_at_a_time(kind: Kind, in_window: bool, past_merge: int) -> bool:
    """A k8s PR merges inside the no-promotion window only when no other landing is past its merge.

    Args:
        kind: What the merging PR changes.
        in_window: Whether the weekly reboot's no-promotion window is open.
        past_merge: How many other landings hold a landing slot.
    """
    return not (kind in FLUX_APPLIES and in_window and past_merge)


def free_turn_is_taken(
    free_since: int, now: int, ready_since: Iterable[int], bound: int
) -> bool:
    """No landing that can use the turn finds it free for longer than `bound`.

    Args:
        free_since: When the turn was last given up, or when the place of the last waiter
            to die went stale, if that is later; the turn is free now.
        now: The time of the check.
        ready_since: For each live landing that waits for the turn, when it could last use
            it: its arrival, or the end of a wait outside the turn.
        bound: The longest a free turn may stay so while a landing could take it.
    """
    return all(now - max(free_since, ready) <= bound for ready in ready_since)


def no_overtaking(taker: Place, ready: Iterable[Place]) -> bool:
    """No live landing that could use the turn asked for it before the one that takes it.

    The order is the ticket, then the PR number as text, as the line serves them.

    Args:
        taker: The place of the landing that takes the turn.
        ready: The places of the other live landings that could use the turn now.
    """
    return all((taker.ticket, taker.pr) < (p.ticket, p.pr) for p in ready)
