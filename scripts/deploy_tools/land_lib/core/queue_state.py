"""The queue for the landing turn, as one landing reads it, and what `schedule` answers.

`queue_machine.schedule` decides over a `QueueState` and does no I/O. A fact the landing has
not read is None there, and `schedule` asks for it with a `Read` or a `ReadKind`. The landing
builds the state from what it reads: `turn._wait` from its own place and the fresh tickets
its stand reads, `batch_members.choose` from the drafts' places the line lists (`line.py`), and
`slots._ask` from the hold, the no-promotion window and the slots, and
`batch_ahead.start_ahead` from the tip the turn's holder published and the CI jobs in flight.
"""

from dataclasses import dataclass
from enum import Enum


class Kind(Enum):
    """What a PR changes, as the queue's rules read it."""

    # A k8s role, cluster-vars, a secret's own file or the service list.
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
    # Whether it may start its batch's run on the tip the turn's holder tests, before the
    # turn frees. A draft asks on each poll that leaves it waiting for the turn.
    NEXT = "next"


class Fact(Enum):
    """A fact of the whole queue that `schedule` asks a landing to read into its state."""

    HOLD = "hold"
    WINDOW = "window"
    PAST_MERGE = "past-merge"
    # The PRs of the batch the turn's holder tests (`QueueState.ahead`).
    AHEAD = "ahead"
    JOBS = "jobs"
    # The tree of master's tip (`QueueState.master`).
    MASTER = "master"


class Rule(Enum):
    """The rule that bars a merge."""

    HOLD = "hold"
    # A k8s PR inside the no-promotion window, while another landing is past its merge.
    WINDOW = "window"
    # A k8s draft inside the no-promotion window, which no holder stacks.
    WINDOW_STACKED = "window-stacked"
    # A landing that holds the `next` grant, which ends before any merge.
    NEXT = "next"


class NextRule(Enum):
    """The rule that withholds the `next` grant from a waiting draft."""

    # The turn's holder published no commit to stack on, or published that its batch is red.
    NO_TIP = "no-tip"
    # The turn's holder stacked the draft in its own batch.
    IN_BATCH = "in-batch"
    OLDER_TICKET = "older-ticket"
    # A PR of a kind no batch holds (`NO_BATCH`).
    LANDS_ALONE = "lands-alone"
    # The jobs in flight leave no room under the cap for one more run's peak.
    JOB_CAP = "job-cap"
    # The draft's run did not start, `queue_machine.START_TRIES` times in a row, on the
    # commit the holder still publishes and the draft's head.
    START_FAILED = "start-failed"
    # The draft's head does not merge onto the commit the holder still publishes.
    CONFLICTS = "conflicts"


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
        conflicts_on: The commit a holder published that its head does not merge onto, as
            its own landing found under the `next` grant, or "".
        bulk: Whether its landing is one of the many a fan-out or a milestone lands
            (`lane.py`). A bulk place ranks behind every single-task place that asked
            less than `queue_machine.BULK_BEHIND_NS` after it.
    """

    pr: str
    head: str = ""
    ticket: int = 0
    kind: Kind | None = None
    conflicts_on: str = ""
    bulk: bool = False


@dataclass(frozen=True)
class FailedStart:
    """A run that did not start under the `next` grant, and how often in a row it failed.

    Attributes:
        tip: The commit the holder published, which the run was to stack on.
        head: The draft's head.
        tries: The starts in a row that failed on this `tip` and `head`.
        conflict_tree: The tree of `tip` when the head does not merge onto it; "" for a
            start that failed for any other reason, a GitHub error included.
    """

    tip: str
    head: str
    tries: int
    conflict_tree: str = ""

    @staticmethod
    def after(
        last: "FailedStart | None", tip: str, head: str, conflict_tree: str
    ) -> "FailedStart":
        """The failure that follows `last`: one more try on its tip and head, else the first."""
        again = last is not None and (last.tip, last.head) == (tip, head)
        tries = last.tries + 1 if last and again else 1
        return FailedStart(tip, head, tries, conflict_tree)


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
        ahead: The PRs whose merges make the tip the turn's holder published, in order, or
            () when it published none. No other landing stacks one of them.
        tip: The commit the turn's holder published, read with `ahead`, or "" when it
            published none.
        ahead_red: Whether the turn's holder published that its batch's run is red, read
            with `ahead`. Its record then names no commit until its own run's.
        jobs: The CI jobs to count as in flight: `queue_machine.run_jobs` of each live run.
        holds_next: Whether `me` holds the `next` grant.
        stacked_on: The tree of the tip the landing's own batch was stacked on under the
            `next` grant, or "" for a landing that started no such run.
        run_on: For `Asks.NEXT`, the commit that the run `me` started under the `next` grant
            was stacked on, or "" while it holds no such run.
        failed_start: For `Asks.NEXT`, the run `me` last failed to start under the grant,
            or None.
        master: The tree of master's tip.
    """

    me: Place
    asks: Asks
    places: tuple[Place, ...] | None = None
    stacked: bool = False
    unfit: frozenset[str] = frozenset()
    hold: str | None = None
    in_window: bool | None = None
    past_merge: bool | None = None
    ahead: tuple[str, ...] | None = None
    tip: str = ""
    ahead_red: bool = False
    jobs: int | None = None
    holds_next: bool = False
    stacked_on: str = ""
    run_on: str = ""
    failed_start: FailedStart | None = None
    master: str | None = None


@dataclass(frozen=True)
class Turn:
    """The landing may try the lock of the turn now."""


@dataclass(frozen=True)
class Stack:
    """The holder may stack the draft at `place` behind the grants before this one."""

    place: Place


@dataclass(frozen=True)
class Next:
    """The landing may start its batch's run stacked on the tip the turn's holder tests.

    It takes the lock of the `next` grant first, and starts nothing while another landing
    holds that lock. The grant ends with the landing's wait for the turn, and a landing
    merges nothing while it holds the grant.
    """


@dataclass(frozen=True)
class Keep:
    """The run the holder started under the `next` grant stands for its batch.

    Master's tip holds the tree the run was stacked on, so the holder stacks nothing again.
    """


@dataclass(frozen=True)
class Drop:
    """The run the landing started under the `next` grant stands for nothing.

    The turn's holder published a commit other than the one the run was stacked on, so
    master never holds the run's tree. The landing cancels the run, gives the grant up and
    asks again.
    """


@dataclass(frozen=True)
class Withheld:
    """A rule keeps the waiting draft from the `next` grant now.

    Attributes:
        rule: The rule.
        before: For `NextRule.OLDER_TICKET`, the place that ranks first
            (`queue_machine.order`).
    """

    rule: NextRule
    before: Place | None = None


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


Grant = Turn | Stack | Next | Keep | Drop | Merge | Read | ReadKind | Barred | Withheld
