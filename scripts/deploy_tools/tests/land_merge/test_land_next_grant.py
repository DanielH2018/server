"""The `next` grant: who `queue_machine.schedule` gives it to, and what its holder may do.

A table for the grant, a table for the run a holder keeps, and a state machine. The machine
stands in for the I/O around `schedule`: one holder of the turn, one holder of the grant,
master as the PRs merged into it, and each run as the tree it tested. It asks `schedule` for
the grant, for the run to keep and for the merge, as `batch.start_ahead`, `batch._kept` and
`slots._ask` do, and checks
the predicates in `core/invariants.py` at every start and every merge.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_next_grant.py
"""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from deploy_tools.land_lib import next_grant
from deploy_tools.land_lib.core import invariants, queue_machine
from deploy_tools.land_lib.core.queue_machine import JOB_CAP, RUN_PEAK_JOBS
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Drop,
    Fact,
    Grant,
    Keep,
    Kind,
    Merge,
    Next,
    Place,
    QueueState,
    Read,
    ReadKind,
    Rule,
    Stack,
)

ME = Place("20", "head-20", 20, Kind.K8S)
# The most jobs in flight beside which one more run still fits under the cap.
ROOM = JOB_CAP - RUN_PEAK_JOBS


def _asked(
    me: Place = ME,
    places: tuple[Place, ...] = (),
    ahead: tuple[str, ...] | None = ("10", "11"),
    jobs: int | None = 0,
    **read,
) -> list[Grant]:
    queue = QueueState(me, Asks.NEXT, places, ahead=ahead, jobs=jobs, **read)
    return queue_machine.schedule(queue)


@pytest.mark.parametrize(
    ("grants", "why"),
    [
        (_asked(), [Next()]),
        (_asked(jobs=ROOM), [Next()]),
        # A member of the holder's batch has an older ticket, and the holder merges it.
        (_asked(places=(Place("11", "head-11", 11),)), [Next()]),
        (_asked(places=(Place("30", "head-30", 30),)), [Next()]),
        (_asked(ahead=None), [Read(Fact.AHEAD)]),
        (_asked(replace(ME, kind=None)), [ReadKind(replace(ME, kind=None))]),
        (_asked(jobs=None), [Read(Fact.JOBS)]),
    ],
)
def test_the_oldest_draft_outside_the_holders_batch_is_granted_next(grants, why):
    assert grants == why


@pytest.mark.parametrize(
    "grants",
    [
        pytest.param(_asked(replace(ME, head="")), id="no-draft-to-stack"),
        pytest.param(_asked(ahead=()), id="the-holder-published-no-tip"),
        pytest.param(_asked(ahead=("10", "20")), id="in-the-holders-batch"),
        pytest.param(
            _asked(places=(Place("15", "head-15", 15),)), id="an-older-draft-waits"
        ),
        pytest.param(
            _asked(places=(Place("15", ticket=15),)), id="an-older-green-head-waits"
        ),
        pytest.param(_asked(replace(ME, kind=Kind.SERIAL)), id="a-serial-pr"),
        pytest.param(_asked(replace(ME, kind=Kind.UNREAD)), id="its-files-unread"),
        pytest.param(_asked(jobs=ROOM + 1), id="one-job-past-the-cap"),
    ],
)
def test_no_other_landing_is_granted_next(grants):
    assert grants == []


def test_a_granted_landing_drops_its_run_once_the_holder_publishes_red_or_another_commit():
    assert _asked(run_on="c1", tip="c2") == [Drop()]
    assert _asked(run_on="c1", tip="", ahead=(), ahead_red=True) == [Drop()]
    assert _asked(run_on="c1", tip="c1") == []
    # The holder publishes no commit once it has merged.
    assert _asked(run_on="c1", tip="", ahead=()) == []
    assert _asked(run_on="c1", ahead=None) == [Read(Fact.AHEAD)]


_COMMIT_ID = st.text("0123456789abcdef", min_size=1, max_size=40)


@given(run_on=_COMMIT_ID, tip=_COMMIT_ID | st.just(""))
def test_a_granted_run_is_dropped_whenever_the_holder_published_red(run_on, tip):
    assert _asked(run_on=run_on, tip=tip, ahead=(), ahead_red=True) == [Drop()]


@given(
    holder=st.integers(min_value=1, max_value=99999),
    word=st.just("red")
    | st.text("-abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=8),
)
def test_a_holder_record_reads_as_red_exactly_when_its_one_word_is_red(holder, word):
    read = next_grant.read(lambda op: f"{holder} {word}\n")
    assert read == (next_grant.RED if word == "red" else None)


def _holder(**read) -> list[Grant]:
    return queue_machine.schedule(
        QueueState(replace(ME, kind=None), Asks.MEMBERS, **read)
    )


def test_a_holder_keeps_its_run_only_while_master_holds_the_tree_it_stacked_on():
    assert _holder(stacked_on="t1") == [Read(Fact.MASTER)]
    assert _holder(stacked_on="t1", master="t1") == [Keep()]
    draft = Place("30", "head-30", 30, Kind.K8S)
    moved = _holder(stacked_on="t1", master="t2", places=(draft,))
    assert moved == [Stack(draft)]


def test_a_landing_that_holds_next_is_barred_from_merging_whatever_its_pr_changes():
    for kind in Kind:
        asked = QueueState(Place("20", kind=kind), Asks.MERGE, holds_next=True)
        assert queue_machine.schedule(asked) == [Barred(Rule.NEXT, Clears.NEVER)]
    free = QueueState(Place("20", kind=Kind.QUIET), Asks.MERGE)
    assert queue_machine.schedule(free) == [Merge()]


def test_a_holder_stacks_no_draft_of_the_batch_ahead():
    drafts = (
        Place("11", "head-11", 11, Kind.K8S),
        Place("30", "head-30", 30, Kind.K8S),
    )
    queue = QueueState(ME, Asks.MEMBERS, drafts, ahead=("10", "11"))
    assert queue_machine.schedule(queue) == [Stack(drafts[1])]


STEPS = settings(stateful_step_count=40)
STARTED = "a landing started its run under the next grant"
KEPT = "a holder kept the run it started before its turn"
RESTACKED = "a holder stacked again, because master had moved off its run's tip"
OVER_CAP = "a draft waited for the jobs in flight to fit under the cap"
RED_AHEAD = "the batch ahead of a started run was red"
NEXT_BARRED = "the landing that holds the next grant asked to merge, and was barred"
DROPPED = "a landing dropped the run it started on a red batch, before its turn"
DROPPED_ON_RED = "a landing dropped its run on a holder that published red"

Schedule = Callable[[QueueState], list[Grant]]
Tree = frozenset[str]


def _id(tree: Tree) -> str:
    """A tree's id, as `schedule` compares two: the PRs merged into it."""
    return "tree:" + ",".join(sorted(tree))


@dataclass
class Batch:
    """One landing's batch and the run that tests it.

    Attributes:
        on: The tree the batch was stacked on.
        tip: The tree its run tests: `on` with every PR of the batch merged.
        green: Whether the run is green, once it has ended.
        merges_on: Master as the holder read it when it formed or kept the batch. The batch
            merges under its label only while master is still that
            (`stale_base.batch_tested`).
        own_run: Once the run is red, the tree the holder's own run tests, which it publishes
            in place of the batch's tip. None for a batch of the holder's PR alone, whose red
            run is the holder's own, and for a holder that publishes no commit of its own.
        red: Whether the holder published `next_grant.RED` and no commit of its own after it.
    """

    prs: tuple[str, ...]
    on: Tree
    green: bool | None = None
    merges_on: Tree = frozenset()
    own_run: Tree | None = None
    red: bool = False

    @property
    def tip(self) -> Tree:
        return self.on | set(self.prs)

    @property
    def published(self) -> tuple[tuple[str, ...], Tree] | None:
        """The PRs and the tree of the tip its holder publishes, or None for none."""
        if self.green is not False:
            return self.prs, self.tip
        if self.own_run is None:
            return None
        return (self.prs[0],), self.own_run


@dataclass
class Pipeline:
    """The turn, the grant, master and every tree a green run recorded."""

    record: Callable[[str], None]
    schedule: Schedule
    master: Tree = frozenset()
    waiting: list[Place] = field(default_factory=list)
    holder: Place | None = None
    batch: Batch | None = None
    next_holder: Place | None = None
    ahead_run: Batch | None = None
    jobs: int = 0
    tested: set[Tree] = field(default_factory=set)
    untested_merges: int = 0
    next_merges: int = 0
    over_cap_starts: int = 0
    held_on_red: int = 0
    red_tips: set[Tree] = field(default_factory=set)

    def _records(self, batch: Batch) -> None:
        """What a green run's gate records: the tree after each PR of the batch."""
        tree = batch.on
        for pr in batch.prs:
            tree = tree | {pr}
            self.tested.add(tree)

    def _members(self, me: Place, queue: QueueState) -> tuple[str, ...]:
        drafts = tuple(replace(p, kind=Kind.K8S) for p in self.waiting if p != me)
        grants = self.schedule(replace(queue, places=drafts))
        return tuple(g.place.pr for g in grants if isinstance(g, Stack))

    def poll(self, me: Place) -> None:
        """A waiting draft asks for the turn's `next` grant, as `batch.start_ahead` does.

        The landing that holds the grant with a run asks too, and drops the run on a `Drop`.
        """
        if self.holder is None or self.next_holder not in (None, me):
            return
        assert self.batch is not None
        published = self.batch.published
        ahead, tip = published if published else ((), None)
        others = tuple(p for p in self.waiting if p != me)
        queue = QueueState(
            me,
            Asks.NEXT,
            others,
            ahead=ahead,
            tip=_id(tip) if tip else "",
            ahead_red=self.batch.red,
            jobs=self.jobs,
        )
        if self.ahead_run:
            on = self.ahead_run.on
            if self.schedule(replace(queue, run_on=_id(on))) != [Drop()]:
                if on in self.red_tips and (self.batch.red or tip not in (None, on)):
                    self.held_on_red += 1
                return
            self.next_holder = self.ahead_run = None
            self.record(DROPPED_ON_RED if self.batch.red else DROPPED)
        if self.schedule(queue) != [Next()]:
            if ahead and self.jobs > ROOM:
                self.record(OVER_CAP)
            return
        if not invariants.run_fits_under_the_cap(self.jobs, RUN_PEAK_JOBS, JOB_CAP):
            self.over_cap_starts += 1
        assert tip is not None
        prs = (me.pr, *self._members(me, QueueState(me, Asks.MEMBERS, ahead=ahead)))
        self.next_holder, self.ahead_run = me, Batch(prs, tip)
        self.record(STARTED)

    def take(self) -> None:
        """The oldest waiting landing takes the free turn, and settles the run it started."""
        me = min(self.waiting, key=lambda p: (p.ticket, p.pr))
        started = self.ahead_run if self.next_holder == me else None
        if self.next_holder == me:
            # The grant ends with the wait for the turn.
            self.next_holder = self.ahead_run = None
        self.holder = me
        queue = QueueState(me, Asks.MEMBERS)
        if started:
            asked = replace(queue, stacked_on=_id(started.on), master=_id(self.master))
            if self.schedule(asked) == [Keep()]:
                self.batch = started
                self.record(KEPT)
            else:
                started = None
                self.record(RESTACKED)
        if not started:
            prs = (me.pr, *self._members(me, queue))
            self.batch = Batch(prs, self.master)
        assert self.batch is not None
        self.batch.merges_on = self.master
        self.waiting = [p for p in self.waiting if p.pr not in self.batch.prs]

    def run_ends(self, green: bool, publishes_own: bool = True) -> None:
        """The holder's run ends; on red, `publishes_own` says whether it publishes its own."""
        assert self.batch is not None
        self.batch.green = green
        if green:
            self._records(self.batch)
            return
        self.red_tips.add(self.batch.tip)
        if len(self.batch.prs) > 1:
            assert self.holder is not None
            if publishes_own:
                self.batch.own_run = self.master | {self.holder.pr}
            else:
                self.batch.red = True
        if self.ahead_run:
            self.record(RED_AHEAD)

    def next_holder_asks_to_merge(self) -> None:
        """The landing that holds the grant asks whether its PR may merge, as `slots._ask` does.

        A landing asks before every merge, with the grant read from its own state. One that
        `schedule` lets through merges its PR on a run of its own.
        """
        me = self.next_holder
        assert me is not None
        asked = QueueState(Place(me.pr, kind=Kind.QUIET), Asks.MERGE, holds_next=True)
        if self.schedule(asked) != [Merge()]:
            self.record(NEXT_BARRED)
            return
        if not invariants.next_holder_merges_nothing(me.pr, me.pr):
            self.next_merges += 1
        self.merge_outside_the_turn(me.pr)

    def merge(self, count: int) -> None:
        """The holder merges the first `count` PRs of its green batch."""
        assert self.batch is not None
        labelled = self.master == self.batch.merges_on
        for pr in self.batch.prs[:count]:
            self.master = self.master | {pr}
            if not labelled:
                # Master moved under the holder, so each PR merges on a run of its own.
                self.tested.add(self.master)
            elif not invariants.merge_makes_a_tested_tree(self.master, self.tested):
                self.untested_merges += 1
        self.holder = self.batch = None

    def merge_outside_the_turn(self, pr: str) -> None:
        """A PR merges on its own green run, as a landing that goes on without the turn does."""
        self.master = self.master | {pr}
        self.tested.add(self.master)


class NextGrant(RuleBasedStateMachine):
    """Drafts that arrive, start runs under the grant, take the turn and merge."""

    schedule = staticmethod(queue_machine.schedule)

    def __init__(self):
        super().__init__()
        self.queue = Pipeline(self.record, self.schedule)
        self.arrived = 0

    def record(self, event: str) -> None:
        """A hook for the coverage test."""

    @rule(polls=st.booleans())
    def a_draft_arrives(self, polls):
        """A draft asks for the turn, and with `polls` the whole line polls at once."""
        self.arrived += 1
        pr = str(100 + self.arrived)
        self.queue.waiting.append(Place(pr, f"head-{pr}", self.arrived, Kind.K8S))
        if polls:
            self.every_waiting_draft_polls()

    @rule(jobs=st.sampled_from([0, ROOM, ROOM + 1, JOB_CAP]))
    def the_jobs_in_flight_change(self, jobs):
        self.queue.jobs = jobs

    @precondition(lambda self: self.queue.waiting)
    @rule()
    def every_waiting_draft_polls(self):
        """The oldest ticket takes a free turn, and each draft left asks for the grant."""
        if self.queue.holder is None:
            self.queue.take()
        for place in list(self.queue.waiting):
            self.queue.poll(place)

    @precondition(lambda self: self.queue.batch and self.queue.batch.green is None)
    @rule()
    def the_holders_run_ends_green(self):
        self.queue.run_ends(True)

    @precondition(lambda self: self.queue.batch and self.queue.batch.green is not False)
    @rule(whole=st.booleans())
    def the_holder_merges_its_batch(self, whole):
        """Every PR of the green batch, or only its own when a member's merge fails.

        The line polls as the turn frees, so the next landing takes it.
        """
        batch = self.queue.batch
        assert batch is not None
        if batch.green is None:
            self.queue.run_ends(True)
        self.queue.merge(len(batch.prs) if whole else 1)
        if self.queue.waiting:
            self.every_waiting_draft_polls()

    @precondition(lambda self: self.queue.batch and self.queue.batch.green is None)
    @rule(publishes_own=st.booleans())
    def the_holders_run_ends_red(self, publishes_own):
        """A red batch's holder publishes its own run's commit, or never does.

        The line polls as the holder publishes, so the landing that holds the grant reads it.
        """
        self.queue.run_ends(False, publishes_own)
        self.every_waiting_draft_polls()

    @precondition(lambda self: self.queue.batch and self.queue.batch.green is False)
    @rule()
    def the_holder_of_a_red_batch_gives_the_turn_up(self):
        self.queue.holder = self.queue.batch = None

    @precondition(lambda self: self.queue.next_holder is not None)
    @rule()
    def the_landing_that_holds_next_asks_to_merge(self):
        self.queue.next_holder_asks_to_merge()

    @rule()
    def a_pr_merges_outside_the_turn(self):
        self.arrived += 1
        self.queue.merge_outside_the_turn(str(100 + self.arrived))

    @invariant()
    def the_landing_that_holds_next_merges_nothing(self):
        assert self.queue.next_merges == 0

    @invariant()
    def every_merge_of_a_batch_makes_a_tree_a_green_run_tested(self):
        assert self.queue.untested_merges == 0

    @invariant()
    def a_run_starts_under_next_only_while_it_fits_under_the_job_cap(self):
        assert self.queue.over_cap_starts == 0

    @invariant()
    def no_poll_keeps_a_run_stacked_on_a_red_batch_once_the_holder_tests_another_tip(
        self,
    ):
        assert self.queue.held_on_red == 0


TestNextGrant = NextGrant.TestCase
TestNextGrant.settings = STEPS


def _breaks(asks: Asks, broken: Schedule) -> Schedule:
    return staticmethod(
        lambda queue: (broken if queue.asks is asks else queue_machine.schedule)(queue)
    )


def _keeps_any_run(queue: QueueState) -> list[Grant]:
    return [Keep()] if queue.stacked_on else queue_machine.schedule(queue)


class KeepsARunWhoseTipMasterMovedOff(NextGrant):
    schedule = _breaks(Asks.MEMBERS, _keeps_any_run)


class StartsARunPastTheJobCap(NextGrant):
    schedule = _breaks(
        Asks.NEXT, lambda queue: queue_machine.schedule(replace(queue, jobs=0))
    )


class KeepsARunStackedOnARedBatch(NextGrant):
    schedule = _breaks(
        Asks.NEXT, lambda queue: queue_machine.schedule(replace(queue, tip=""))
    )


class KeepsARunWhileTheHolderPublishesRed(NextGrant):
    schedule = _breaks(
        Asks.NEXT, lambda queue: queue_machine.schedule(replace(queue, ahead_red=False))
    )


class MergesWhileItHoldsNext(NextGrant):
    schedule = _breaks(
        Asks.MERGE,
        lambda queue: queue_machine.schedule(replace(queue, holds_next=False)),
    )


@pytest.mark.parametrize(
    "machine",
    [
        KeepsARunWhoseTipMasterMovedOff,
        StartsARunPastTheJobCap,
        KeepsARunStackedOnARedBatch,
        KeepsARunWhileTheHolderPublishesRed,
        MergesWhileItHoldsNext,
    ],
)
def test_the_machine_fails_a_rule_that_breaks_an_invariant(machine):
    with pytest.raises(AssertionError):
        run_state_machine_as_test(machine, settings=STEPS)


def test_the_generated_queues_reach_every_event():
    """Non-vacuity: a generator that never started a run would pass every invariant.

    The two drops are pinned below instead: each needs one of a few hundred generated runs,
    and Hypothesis mixes constants from every loaded module into its draws, so a test
    session that imports other modules first can draw none of them.
    """
    seen: set[str] = set()

    class Recording(NextGrant):
        def record(self, event: str) -> None:
            seen.add(event)

    run_state_machine_as_test(Recording, settings=STEPS)
    assert {STARTED, KEPT, RESTACKED, OVER_CAP, RED_AHEAD, NEXT_BARRED} <= seen


@pytest.mark.parametrize(
    ("publishes_own", "event", "mutant"),
    [
        (True, DROPPED, KeepsARunStackedOnARedBatch),
        (False, DROPPED_ON_RED, KeepsARunWhileTheHolderPublishesRed),
    ],
)
def test_a_landing_drops_its_run_on_a_red_batch(publishes_own, event, mutant):
    """A holder's batch of two goes red while a third draft's run waits on its tip."""
    for machine, holds_on_red in ((mutant, True), (NextGrant, False)):
        state, seen = machine(), set()
        state.queue.record = seen.add
        for polls in (False, True, True):
            state.a_draft_arrives(polls=polls)
        state.the_holders_run_ends_red(publishes_own=publishes_own)
        assert bool(state.queue.held_on_red) is holds_on_red
    assert event in seen
