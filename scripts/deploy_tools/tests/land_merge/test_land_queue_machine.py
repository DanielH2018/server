"""Who takes the landing turn, which drafts its holder stacks and when it merges.

The machine drives `queue_machine.schedule`, the function `turn._wait`, `batch_members.choose` and
`slots._ask` call, through arrivals, polls, merges, verdicts, step-outs and deaths, and
checks the predicates in `core/invariants.py` after every step. It stands in for the I/O
around that function: one holder slot for the `flock`, a poll every `MERGE_POLL_S`, a ticket
from the machine's clock at each arrival, a place that stays in the line for `line.FRESH_S`
after its landing dies, one owner of the serial lock, and a landing slot for each landing
between its merge and its verdict. Each call builds its `QueueState` the way its caller in
`land_lib` does, and answers each read `schedule` asks for from the machine's own state. The
seed and the example count come from `tests/hypothesis_profiles.py`; only the sequence
length is set here.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_queue_machine.py
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core import invariants, queue_machine
from deploy_tools.land_lib.core.queue_machine import MAX_STACKED
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Fact,
    Grant,
    Kind,
    Merge,
    Place,
    QueueState,
    Read,
    ReadKind,
    Rule,
    SerialLock,
    Stack,
    TakeSerialLock,
    Turn,
)
from deploy_tools.land_lib.options import MERGE_POLL_S

STEPS = settings(stateful_step_count=40)
BATCH_FULL = "a batch held every PR it may"
SERIAL_LEFT = "a holder left a serial draft in the line"
DEAD_STACKED = "a holder stacked a dead landing's fresh place"
STEPPED_OUT = "a holder stepped out of the turn"
DEFERRED_TO_DEAD = "a landing left a free turn to a dead landing's ticket"
SERIAL_MERGED = "a serial PR merged"
SERIAL_DRAINED = "a serial PR waited in the turn for the landings past their merge"
SERIAL_YIELDED = "a serial PR yielded the turn to the line"
WAITED_FOR_SERIAL = "a landing waited in line for the serial landing to end"
QUIET_PASSED = "a quiet PR merged beside a live serial landing"
STACK_BARRED = "a holder left a draft the serial landing bars in the line"
WINDOW_REFUSED = "a landing was refused inside the no-promotion window"

Schedule = Callable[[QueueState], list[Grant]]


@dataclass
class Waiter:
    """One landing that waits for the turn, or holds it.

    Attributes:
        place: Its place, whose ticket is its arrival and stays through every step-out.
        ready_since: When it could last use the turn: its arrival, or the end of a wait
            outside the turn. Later than the machine's clock during that wait, while the
            landing stands nowhere.
        died_at: When its process ended without leaving the line, or None while it lives.
        yielded: Whether it spent the first of its merge budgets yielding the turn.
    """

    place: Place
    kind: Kind
    next_poll: int
    ready_since: int
    died_at: int | None = None
    yielded: bool = False


class Landings:
    """The turn, the landings that wait for it, their batches, and the landings past a merge."""

    def __init__(self, record: Callable[[str], None], schedule: Schedule) -> None:
        self.record, self.schedule = record, schedule
        self.now = 0
        self.holder: Waiter | None = None
        self.free_since = 0
        self.last_death = -line.FRESH_S
        self.waiting: dict[str, Waiter] = {}
        self.batches: list[list[str]] = []
        self.overtakes = 0
        self.in_window = False
        # The PR whose landing holds the serial lock, from its take to its process's end.
        self.serial_owner = ""
        # The PR of each landing that holds a slot, between its merge and its verdict.
        self.past_merge: list[str] = []
        self.unsafe_merges = 0

    def _fresh(self, w: Waiter) -> bool:
        return w.died_at is None or self.now - w.died_at < line.FRESH_S

    def ready(self) -> list[Waiter]:
        """The live landings that could use the turn now."""
        return [
            w
            for w in self.waiting.values()
            if w.died_at is None and w.ready_since <= self.now
        ]

    def _places(self) -> tuple[Place, ...]:
        """The fresh places in the line: every waiter's but one out of the turn for a wait."""
        return tuple(
            w.place
            for w in self.waiting.values()
            if w.ready_since <= self.now and self._fresh(w)
        )

    def _drafts(self) -> tuple[Place, ...]:
        """The drafts' places the line lists, as `turn.waiting` reads them."""
        return tuple(p for p in self._places() if p.head)

    def _bar(self, w: Waiter, stacked: bool = False) -> Barred | None:
        """What bars `w`'s merge, as `slots._ask` asks: each read answered, the lock taken."""
        pr = w.place.pr
        queue = QueueState(
            Place(pr, kind=w.kind),
            Asks.MERGE,
            stacked=stacked,
            serial_lock=SerialLock.MINE if self.serial_owner == pr else None,
        )
        anothers = self.serial_owner not in ("", pr)
        while True:
            (grant,) = self.schedule(queue)
            match grant:
                case Read(Fact.HOLD):
                    queue = replace(queue, hold="")
                case Read(Fact.WINDOW):
                    queue = replace(queue, in_window=self.in_window)
                case Read(Fact.BUDGET):
                    queue = replace(queue, first_budget_left=0 if w.yielded else 1)
                case Read(Fact.LINE):
                    queue = replace(queue, places=self._drafts())
                case Read(Fact.SERIAL_LOCK):
                    lock = SerialLock.ANOTHERS if anothers else SerialLock.FREE
                    queue = replace(queue, serial_lock=lock)
                case Read(Fact.PAST_MERGE):
                    queue = replace(queue, past_merge=bool(self.past_merge))
                case TakeSerialLock():
                    if not anothers:
                        self.serial_owner = pr
                    lock = SerialLock.ANOTHERS if anothers else SerialLock.MINE
                    queue = replace(queue, serial_lock=lock)
                case Barred():
                    return grant
                case _:
                    assert grant == Merge()
                    return None

    def _members(self, w: Waiter) -> list[Place]:
        """The drafts the holder stacks, as `batch_members.choose` asks: one kind read at a time."""
        queue = QueueState(replace(w.place, kind=w.kind), Asks.MEMBERS, self._drafts())
        members: list[Place] = []
        while True:
            stacked = {p.pr for p in members}
            grant = next(
                (
                    g
                    for g in self.schedule(queue)
                    if not (isinstance(g, Stack) and g.place.pr in stacked)
                ),
                None,
            )
            if isinstance(grant, ReadKind):
                kind = self.waiting[grant.place.pr].kind
                places = tuple(
                    replace(p, kind=kind) if p == grant.place else p
                    for p in queue.places or ()
                )
                queue = replace(queue, places=places)
            elif isinstance(grant, Stack):
                bar = self._bar(self.waiting[grant.place.pr], stacked=True)
                if bar:
                    if bar.rule is Rule.SERIAL_LIVE:
                        self.record(STACK_BARRED)
                    queue = replace(queue, unfit=queue.unfit | {grant.place.pr})
                else:
                    members.append(grant.place)
            else:
                return members

    def _grant(self, w: Waiter) -> None:
        others = [o.place for o in self.ready() if o is not w]
        if not invariants.no_overtaking(w.place, others):
            self.overtakes += 1
        del self.waiting[w.place.pr]
        self.holder = w
        members: list[Place] = []
        if w.place.head:
            drafts = self._drafts()
            members = self._members(w)
            if any(self.waiting[p.pr].kind is Kind.SERIAL for p in drafts):
                self.record(SERIAL_LEFT)
            if any(self.waiting[p.pr].died_at is not None for p in members):
                self.record(DEAD_STACKED)
            for member in members:
                del self.waiting[member.pr]
        if len(members) == MAX_STACKED - 1:
            self.record(BATCH_FULL)
        self.batches.append([w.place.pr, *(p.pr for p in members)])

    def _may_take(self, me: Place, others: tuple[Place, ...]) -> bool:
        # As `turn._wait` asks: with the other fresh places its stand reads.
        return self.schedule(QueueState(me, Asks.TURN, others)) == [Turn()]

    def _poll(self, w: Waiter) -> None:
        others = tuple(p for p in self._places() if p != w.place)
        if self.holder is None and self._may_take(w.place, others):
            self._grant(w)
            return
        if self.holder is None:
            older = [p for p in others if not self._may_take(w.place, (p,))]
            if older and all(self.waiting[p.pr].died_at is not None for p in older):
                self.record(DEFERRED_TO_DEAD)
        w.next_poll = self.now + MERGE_POLL_S

    def arrive(self, pr: str, draft: bool, kind: Kind) -> None:
        """A landing asks for the turn, and takes it at once if it may."""
        w = Waiter(
            Place(pr, f"head-{pr}" if draft else "", self.now), kind, self.now, self.now
        )
        self.waiting[pr] = w
        self._poll(w)

    def release(self) -> None:
        """The holder ends without a merge, and gives the turn and the serial lock up."""
        w = self.holder
        assert w is not None
        if self.serial_owner == w.place.pr:
            self.serial_owner = ""
        self.holder, self.free_since = None, self.now

    def merge(self) -> None:
        """The holder asks to merge, and merges, waits or ends as `slots` would on the answer."""
        w = self.holder
        assert w is not None
        pr = w.place.pr
        bar = self._bar(w)
        if bar is None:
            live = self.serial_owner not in ("", pr)
            if not invariants.serial_merges_alone(w.kind, live, len(self.past_merge)):
                self.unsafe_merges += 1
            if w.kind is Kind.SERIAL:
                self.record(SERIAL_MERGED)
            if w.kind is Kind.QUIET and live:
                self.record(QUIET_PASSED)
            self.past_merge += self.batches[-1]
            self.holder, self.free_since = None, self.now
        elif bar.clears is Clears.VERDICTS:
            self.record(SERIAL_DRAINED)
        elif bar.clears is Clears.NEVER:
            self.record(WINDOW_REFUSED)
            self.release()
        else:
            w.yielded = bar.rule is Rule.YIELDS
            self.record(SERIAL_YIELDED if w.yielded else WAITED_FOR_SERIAL)
            self.step_out(MERGE_POLL_S)

    def verdict(self, which: int) -> None:
        """A landing past its merge reaches its verdict, and its process ends."""
        pr = self.past_merge.pop(which % len(self.past_merge))
        if self.serial_owner == pr:
            self.serial_owner = ""

    def step_out(self, wait_s: int) -> None:
        """The holder gives the turn back for a wait of `wait_s`, then asks with its head."""
        w = self.holder
        assert w is not None
        self.holder, self.free_since = None, self.now
        w.ready_since = w.next_poll = self.now + wait_s
        self.waiting[w.place.pr] = w
        self.record(STEPPED_OUT)

    def die(self, pr: str) -> None:
        """A waiting landing's process ends without leaving the line."""
        self.waiting[pr].died_at = self.last_death = self.now

    def tick(self, seconds: int) -> None:
        """Let `seconds` pass, running each poll that falls due, in time order."""
        end = self.now + seconds
        while due := [
            w for w in self.waiting.values() if w.died_at is None and w.next_poll <= end
        ]:
            w = min(due, key=lambda w: (w.next_poll, w.place.pr))
            self.now = max(self.now, w.next_poll)
            self._poll(w)
        self.now = end
        for pr, w in list(self.waiting.items()):
            if not self._fresh(w):
                del self.waiting[pr]


class TurnQueue(RuleBasedStateMachine):
    """Landings that arrive, poll, hold the turn, step out of it and die."""

    schedule = staticmethod(queue_machine.schedule)

    def __init__(self):
        super().__init__()
        self.landings = Landings(self.record, self.schedule)
        self.seen: set[str] = set()
        self.serial: set[str] = set()

    def record(self, event: str) -> None:
        """A hook for the coverage test."""

    # Four-digit numbers among five-digit ones: the line orders its files by name, not number.
    @rule(
        pr=st.integers(9990, 10030).map(str),
        draft=st.sampled_from([True, True, True, False]),
        kind=st.sampled_from(
            [Kind.K8S, Kind.OTHER, Kind.QUIET, Kind.QUIET, Kind.SERIAL, Kind.SERIAL]
        ),
    )
    def arrive(self, pr, draft, kind):
        if pr not in self.seen:
            self.seen.add(pr)
            if kind is Kind.SERIAL:
                self.serial.add(pr)
            self.landings.arrive(pr, draft, kind)

    @rule(first=st.sampled_from(range(10500, 10700, MAX_STACKED)))
    def a_fan_out_arrives(self, first):
        """As many drafts as one batch holds, started together."""
        for pr in range(first, first + MAX_STACKED):
            self.arrive(str(pr), True, Kind.K8S)

    @rule(pr=st.integers(9000, 9040).map(str))
    def a_serial_pr_asks_to_merge_as_it_arrives(self, pr):
        """A serial PR with a green head, which merges at once when the turn is free."""
        self.arrive(pr, False, Kind.SERIAL)
        self.merge()

    @rule(seconds=st.sampled_from([7, 30, 45, 300]))
    def tick(self, seconds):
        self.landings.tick(seconds)

    @precondition(lambda self: self.landings.holder is not None)
    @rule()
    def release(self):
        self.landings.release()

    @rule()
    def merge(self):
        """The holder asks to merge, after a poll that gives a free turn its next holder."""
        if self.landings.holder is None:
            self.landings.tick(MERGE_POLL_S)
        if self.landings.holder is not None:
            self.landings.merge()

    @precondition(lambda self: self.landings.past_merge)
    @rule(which=st.integers(0, 40))
    def verdict(self, which):
        self.landings.verdict(which)

    @rule(opens=st.sampled_from([False, False, False, True]))
    def the_no_promotion_window_moves(self, opens):
        self.landings.in_window = opens

    @precondition(lambda self: self.landings.holder is not None)
    @rule(wait_s=st.sampled_from([60, 600]))
    def step_out(self, wait_s):
        self.landings.step_out(wait_s)

    @precondition(lambda self: self.landings.ready())
    @rule(which=st.integers(0, 40))
    def die(self, which):
        live = sorted(w.place.pr for w in self.landings.ready())
        self.landings.die(live[which % len(live)])

    @invariant()
    def a_free_turn_goes_to_a_waiting_landing_within_one_poll_of_the_last_dead_ticket(
        self,
    ):
        if self.landings.holder is None:
            assert invariants.free_turn_is_taken(
                max(self.landings.free_since, self.landings.last_death + line.FRESH_S),
                self.landings.now,
                [w.ready_since for w in self.landings.ready()],
                MERGE_POLL_S,
            )

    @invariant()
    def no_landing_that_can_use_the_turn_sees_a_later_arrival_take_it(self):
        assert self.landings.overtakes == 0

    @invariant()
    def a_serial_pr_merges_only_when_no_other_landing_is_past_its_merge(self):
        assert self.landings.unsafe_merges == 0

    @invariant()
    def a_batch_holds_no_serial_pr(self):
        for stacked in self.landings.batches[-1:]:
            assert invariants.serial_lands_alone(stacked, self.serial)


TestTurnQueue = TurnQueue.TestCase
TestTurnQueue.settings = STEPS


def _breaks(asks: Asks, broken: Schedule) -> Schedule:
    """`schedule`, but for a landing that asks for `asks`, which `broken` answers."""
    return staticmethod(
        lambda queue: (broken if queue.asks is asks else queue_machine.schedule)(queue)
    )


def _every_kind_stacks(queue: QueueState) -> list[Grant]:
    places = tuple(replace(p, kind=Kind.K8S) for p in queue.places or ())
    me = replace(queue.me, kind=Kind.K8S)
    return queue_machine.schedule(replace(queue, me=me, places=places))


def _reads_no_slot(queue: QueueState) -> list[Grant]:
    return queue_machine.schedule(replace(queue, past_merge=False))


def _reads_no_serial_lock(queue: QueueState) -> list[Grant]:
    if queue.me.kind is Kind.SERIAL:
        return queue_machine.schedule(queue)
    return queue_machine.schedule(replace(queue, serial_lock=SerialLock.FREE))


class StacksASerialPr(TurnQueue):
    schedule = _breaks(Asks.MEMBERS, _every_kind_stacks)


class NeverTakesTheTurn(TurnQueue):
    schedule = _breaks(Asks.TURN, lambda queue: [])


class RacesForTheTurn(TurnQueue):
    """Every landing tries a free turn, so the first poll after a release takes it."""

    schedule = _breaks(Asks.TURN, lambda queue: [Turn()])


class MergesASerialPrBesideALandingPastItsMerge(TurnQueue):
    schedule = _breaks(Asks.MERGE, _reads_no_slot)


class MergesBesideALiveSerialLanding(TurnQueue):
    schedule = _breaks(Asks.MERGE, _reads_no_serial_lock)


@pytest.mark.parametrize(
    "machine",
    [
        StacksASerialPr,
        NeverTakesTheTurn,
        RacesForTheTurn,
        MergesASerialPrBesideALandingPastItsMerge,
        MergesBesideALiveSerialLanding,
    ],
)
def test_the_machine_fails_a_rule_that_breaks_an_invariant(machine):
    with pytest.raises(AssertionError):
        run_state_machine_as_test(machine, settings=STEPS)


def test_the_generated_queues_reach_every_event():
    """Non-vacuity: a generator that never filled a batch would pass every invariant."""
    seen: set[str] = set()

    class Recording(TurnQueue):
        def record(self, event: str) -> None:
            seen.add(event)

    run_state_machine_as_test(Recording, settings=STEPS)
    assert seen == {
        BATCH_FULL,
        SERIAL_LEFT,
        DEAD_STACKED,
        STEPPED_OUT,
        DEFERRED_TO_DEAD,
        SERIAL_MERGED,
        SERIAL_DRAINED,
        SERIAL_YIELDED,
        WAITED_FOR_SERIAL,
        QUIET_PASSED,
        STACK_BARRED,
        WINDOW_REFUSED,
    }
