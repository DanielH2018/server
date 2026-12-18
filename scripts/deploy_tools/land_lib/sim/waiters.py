"""What the replay moves: the policy it serves the turn by, each landing in the line, each batch.

`simulator.py` moves them through the replay's events. The poll arithmetic here is the one
`turn._wait` counts a wait by.
"""

import itertools
import math
from dataclasses import dataclass, field

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import FailedStart, Kind, Place
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.sim.records import Ask, Landing

# Added to a serial PR's ticket under `serial-last`: more milliseconds than any epoch holds.
_BEHIND = 10**15


@dataclass(frozen=True)
class Policy:
    """One way of serving the turn: what a landing reads, how a grant reaches it, the batch.

    Attributes:
        depth: How many landings may have a batch's run in flight at once: the turn's
            holder, and past 1 the landing that holds the `next` grant.
        capped: Whether the `next` grant counts the jobs in flight against the job cap.
        serial_last: Whether a serial PR's ticket stands behind every other place's.
    """

    name: str
    tickets: bool = True
    pushed: bool = False
    max_stacked: int = queue_machine.MAX_STACKED
    depth: int = 1
    capped: bool = False
    serial_last: bool = False


def counted(seconds: float, poll_s: float) -> int:
    """`seconds` of waiting as `turn._wait` counts them: `MERGE_POLL_S` for each whole poll of `poll_s`."""
    return MERGE_POLL_S * int((seconds + 0.001) // poll_s)


def first_poll(asked: float, at: float, poll_s: float) -> float:
    """The first poll at or after `at` of a landing that asked at `asked` and polls every `poll_s`."""
    return asked + poll_s * math.ceil((at - asked - 0.001) / poll_s)


@dataclass(eq=False)
class Waiter:
    """One landing as the replay moves it: the ask it is in and what it has waited."""

    landing: Landing
    ticket: int
    asks: tuple[Ask, ...] = ()
    index: int = 0
    asked: float = 0.0
    waited: int = 0
    draft: bool = False
    batch: "Batch | None" = None
    # Whether it waits again after a step out of the turn, a wait that asks for no `next` grant.
    stepped_out: bool = False
    # The run it last failed to start under the `next` grant, which `schedule` counts.
    failed_start: FailedStart | None = None

    @property
    def ask(self) -> Ask:
        return self.asks[self.index]

    @property
    def timeout_s(self) -> float:
        """The seconds from its ask to its poll at `merge_timeout`, which `turn._wait` counts in polls."""
        return math.ceil(CI_TIMEOUT_S / MERGE_POLL_S) * self.landing.poll_s

    def place(self, policy: Policy) -> Place:
        head = self.landing.pr if self.draft else ""
        ticket = self.ticket if policy.tickets else 0
        if policy.serial_last and self.landing.kind is Kind.SERIAL:
            ticket += _BEHIND
        return Place(self.landing.pr, head, ticket, self.landing.kind)


@dataclass(eq=False)
class Batch:
    """The drafts one holder stacked, when it gives the turn back, and whether it has.

    Attributes:
        members: The drafts the holder merges behind its own PR when the batch is green.
        green: Whether the holder's PR and every one of `members` merge.
        tip_at: When the holder publishes the tip its run tests: once the run has started
            and the holder holds the turn. Never, for a holder that starts no run, or that
            stacks no draft and whose record shows it published no tip (`records.Ask.tip`).
        refused: Whether the holder's landing ended at `released` with its PR unmerged,
            because its wait in the turn for the verdicts passed `queue_machine.DRAIN_S`.
        split_at: When a red batch splits, and its members go back to the line while the
            holder tests its own PR. Never, for a batch that does not split.
        parted: The members the split sent back to the line. Until the holder gives the turn
            back, no holder stacks them.
        stopped: The drafts of a green run from the first member the holder did not merge
            on. They land alone once it gives the turn back.
    """

    members: list[Waiter]
    green: bool
    released: float = 0.0
    settled: bool = False
    tip_at: float = math.inf
    refused: bool = False
    split_at: float = math.inf
    parted: list[Waiter] = field(default_factory=list)
    stopped: list[Waiter] = field(default_factory=list)

    @staticmethod
    def formed(stacked: list[Waiter], merged: bool, green_run: bool) -> "Batch":
        """The batch a holder forms of the drafts it `stacked`, in order.

        Args:
            merged: Whether the holder's own PR merges.
            green_run: Whether the holder's record shows its batch's run green, because it
                merged a member in Merged. It then merges the members up to the first whose
                ask did not merge, as `batch._merge_members` does, and stops there.
                Otherwise the batch is green only when every member merges.
        """
        if not green_run:
            return Batch(stacked, merged and all(m.ask.merged for m in stacked))
        merging = list(itertools.takewhile(lambda m: m.ask.merged, stacked))
        return Batch(merging, merged, stopped=stacked[len(merging) :])

    @property
    def whole(self) -> bool:
        """Whether every PR the run tests merges, so master comes to hold the tree it tested."""
        return self.green and not self.stopped

    def tip(self, holder: Waiter) -> tuple[str, ...]:
        """The PRs whose merges make the tip `holder` publishes for the `next` grant, in order."""
        return tuple(w.landing.pr for w in (holder, *self.members, *self.stopped))
