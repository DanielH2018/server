"""The queue for the landing turn, as one landing reads it, and what `schedule` answers.

`queue_machine.schedule` decides over a `QueueState` and does no I/O. A fact the landing has
not read is None there, and `schedule` asks for it with a `Read` or a `ReadKind`. The landing
builds the state from what it reads: `turn._wait` from its own place and the fresh tickets
its stand reads, `batch_members.choose` from the drafts' places the line lists (`line.py`), and
`slots._ask` from the hold, the no-promotion window and the slots.
"""

from dataclasses import dataclass
from enum import Enum


class Kind(Enum):
    """What a PR changes, as the queue's rules read it."""

    # A k8s role, a secret's file or the service list.
    K8S = "k8s"
    # The role of a forward-only pin. It meets every rule K8S meets, and no batch holds it.
    PIN = "pin"
    # It may move a bundle and changes none of those.
    OTHER = "other"
    # Documents and tests alone: it moves no bundle, so no promotion it shares can fail it.
    QUIET = "quiet"
    # Its files could not be read. No rule bars it, and no batch holds it.
    UNREAD = "unread"


# What Flux applies, so `DEPLOY_HOLD` and the no-promotion window bar it.
FLUX_APPLIES = frozenset({Kind.K8S, Kind.PIN})
# No batch holds one. CI judges a batch as one diff, and `validate/cluster_pins.py` refuses
# a diff that bumps a forward-only pin beside any other change.
NO_BATCH = frozenset({Kind.PIN, Kind.UNREAD})


class Asks(Enum):
    """What a landing asks the queue for."""

    TURN = "turn"
    # The drafts to stack behind its own, as the turn's holder.
    MEMBERS = "members"
    # Whether its PR may merge now. A draft asks before its run too.
    MERGE = "merge"


class Fact(Enum):
    """A fact of the whole queue that `schedule` asks a landing to read into its state."""

    HOLD = "hold"
    WINDOW = "window"
    PAST_MERGE = "past-merge"


class Rule(Enum):
    """The rule that bars a merge."""

    HOLD = "hold"
    # A k8s PR inside the no-promotion window, while another landing is past its merge.
    WINDOW = "window"
    # A k8s draft inside the no-promotion window, which no holder stacks.
    WINDOW_STACKED = "window-stacked"


@dataclass(frozen=True)
class Place:
    """One landing in the queue.

    Attributes:
        pr: Its PR's number, as the line names the PR's file.
        head: The head of its draft that has had no CI run, which a holder can stack, or ""
            for a landing with nothing to stack.
        ticket: When its landing first asked for the turn, in nanoseconds on the turn host's
            clock. 0 for a place a landing on older code wrote, which holds no ticket.
        kind: What its PR changes, or None while its files are not read.
        bulk: Whether its landing is one of the many a fan-out or a milestone lands
            (`lane.py`). A bulk place ranks behind every single-task place that asked
            less than `queue_machine.BULK_BEHIND_NS` after it.
    """

    pr: str
    head: str = ""
    ticket: int = 0
    kind: Kind | None = None
    bulk: bool = False


@dataclass(frozen=True)
class QueueState:
    """The queue as the landing at `me` has read it. A field that is None is not read yet.

    Attributes:
        me: The landing that asks.
        asks: What it asks for.
        places: The other landings' fresh places. For `Asks.TURN`, every one. Otherwise the
            drafts in the line, which is () when the line cannot be read.
        stacked: Whether `me` is a draft a holder would stack. Its holder merges it before
            it holds a slot.
        unfit: The PRs of the drafts a check outside the queue's rules left out of the batch.
        hold: Why `DEPLOY_HOLD` refuses a k8s PR, or "" when it does not.
        in_window: Whether the weekly reboot's no-promotion window is open.
        past_merge: Whether another landing holds a landing slot.
    """

    me: Place
    asks: Asks
    places: tuple[Place, ...] | None = None
    stacked: bool = False
    unfit: frozenset[str] = frozenset()
    hold: str | None = None
    in_window: bool | None = None
    past_merge: bool | None = None


@dataclass(frozen=True)
class Turn:
    """The landing may try the lock of the turn now."""


@dataclass(frozen=True)
class Stack:
    """The holder may stack the draft at `place` behind the grants before this one."""

    place: Place


@dataclass(frozen=True)
class Merge:
    """No rule bars the landing's merge."""


@dataclass(frozen=True)
class Read:
    """The landing reads `fact` into the state and asks again."""

    fact: Fact


@dataclass(frozen=True)
class ReadKind:
    """The holder reads what the draft at `place` changes into that place and asks again."""

    place: Place


@dataclass(frozen=True)
class Barred:
    """A rule keeps the landing's PR from merging now."""

    rule: Rule


Grant = Turn | Stack | Merge | Read | ReadKind | Barred
