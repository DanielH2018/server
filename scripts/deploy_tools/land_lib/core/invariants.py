"""The invariants of `docs/deploy/landing/landing-architecture.md` that the queue's decisions bear on.

Each is a predicate over plain values, and the Hypothesis state machine in
`scripts/deploy_tools/tests/land_merge/test_land_queue_machine.py` checks every one after every
step it drives through `queue_machine.schedule`. The machine in `test_land_next_grant.py`
checks the three that the `next` grant bears on.
"""

from collections.abc import Collection, Iterable, Sequence

from deploy_tools.land_lib.core.queue_state import Kind, Place


def serial_lands_alone(batch: Sequence[str], serial: Collection[str]) -> bool:
    """A batch of more than one PR holds no serial PR, the holder's own included.

    The batch half of the *Serial alone* invariant.
    """
    return len(batch) == 1 or not set(batch) & set(serial)


def serial_merges_alone(kind: Kind, serial_live: bool, past_merge: int) -> bool:
    """A serial PR merges only when no other landing is past its merge.

    The merge half of the *Serial alone* invariant, with its other clause: no PR that moves
    a bundle merges while another landing holds the serial lock.

    Args:
        kind: What the merging PR changes.
        serial_live: Whether another landing holds the serial lock.
        past_merge: How many other landings hold a landing slot.
    """
    if kind is Kind.SERIAL:
        return not serial_live and not past_merge
    return kind is Kind.QUIET or not serial_live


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


def next_holder_merges_nothing(merging: str, next_holder: str) -> bool:
    """The landing that holds the `next` grant is not the one that merges.

    `schedule` bars the merge of a landing that asks while it holds the grant
    (`Rule.NEXT`), and the landing gives the grant up when its wait for the turn ends.

    Args:
        merging: The PR of the landing that makes the merge.
        next_holder: The PR of the landing that holds the grant, or "" when none does.
    """
    return merging != next_holder


def merge_makes_a_tested_tree[Tree](made: Tree, tested: Collection[Tree]) -> bool:
    """The *Tested-tree merge* invariant, for a merge under the batch's label.

    A PR its batch's run stands for merges with no run of its own, so the tree its merge
    makes must be one a green run recorded.

    Args:
        made: The tree master holds after the merge.
        tested: Every tree a green run recorded.
    """
    return made in tested


def run_fits_under_the_cap(jobs: int, run_peak: int, cap: int) -> bool:
    """A run that starts under the `next` grant fits beside the jobs in flight.

    Args:
        jobs: The CI jobs queued or running when the run starts.
        run_peak: The most jobs one run keeps in flight.
        cap: The concurrent jobs GitHub runs.
    """
    return jobs + run_peak <= cap
