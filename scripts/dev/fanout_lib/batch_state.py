"""The states `fanout.py place status` reads a batch as, named once.

`status.parse_status` and its reconcilers set them, every reader takes the members, and `tier`
matches on all of them.
"""

from enum import StrEnum
from typing import assert_never

from lib.exit_codes import (
    FANOUT_PLACE_BATCH_FAILED,
    FANOUT_PLACE_FAILED,
    FANOUT_PLACE_OK,
    FANOUT_PLACE_UNREAD,
)


class BatchState(StrEnum):
    """One batch's state, recomputed from its unit, report, landing log and PR on every read.

    It is not a state machine: no transition is recorded, so a read can move a batch to any
    state. `status --json` and `cc-wait fanout` carry the value as its string.
    """

    RUNNING = "running"
    # The final text names a PR, and on the landing host a `VERDICT:` line with it.
    DONE = "done"
    # `land_result.park_line` wrote its final line; its sub-coordinator re-lands it, so it needs
    # attention and no page.
    PARKED = "parked"
    # A clean finish whose final text names a blocker line instead of a PR.
    NEEDS_INPUT = "needs-input"
    NO_PR = "no-pr"
    NO_VERDICT = "no-verdict"
    # The unit ended cleanly but left no report behind it.
    NO_REPORT = "no-report"
    FAILED = "failed"
    # GitHub holds the batch's PR as merged.
    LANDED = "landed"
    # The manifest records the batch's worktree as removed.
    CLEANED = "cleaned"
    # The batch's host could not be read: a timeout or a refused ssh.
    UNREAD = "unread"


def tier(state: BatchState) -> int:
    """The exit tier a batch in `state` gives `fanout.py place status`."""
    match state:
        case (
            BatchState.RUNNING
            | BatchState.DONE
            | BatchState.LANDED
            | BatchState.CLEANED
        ):
            return FANOUT_PLACE_OK
        case BatchState.NO_REPORT:
            # Tier 1, not 5: nothing here says the work failed, only that neither the unit nor
            # the forge can say what became of it. A 5 would send an operator to a stderr log
            # that a finished batch has already deleted along with its worktree.
            return FANOUT_PLACE_FAILED
        case (
            BatchState.NEEDS_INPUT
            | BatchState.NO_PR
            | BatchState.PARKED
            | BatchState.NO_VERDICT
        ):
            # Tier 1, not 5: the session ended cleanly and its final text is the thing to
            # read. Not 0: someone has to act.
            return FANOUT_PLACE_FAILED
        case BatchState.FAILED:
            return FANOUT_PLACE_BATCH_FAILED
        case BatchState.UNREAD:
            return FANOUT_PLACE_UNREAD
        case _:
            assert_never(state)


# The key a resumed unit sets in its report when it ran no phase and no landing.
RAN_NOTHING = "ran_nothing"
