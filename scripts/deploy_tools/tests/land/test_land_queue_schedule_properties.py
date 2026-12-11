"""The drafts `queue_machine.schedule` stacks, and who it grants `next`, over every queue.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_queue_schedule_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_machine import MAX_STACKED, START_TRIES
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    FailedStart,
    Kind,
    Next,
    NextRule,
    Place,
    QueueState,
    Stack,
    Turn,
    Withheld,
)

_kinds = st.lists(st.sampled_from([*Kind, None]), max_size=10)


@given(max_stacked=st.integers(1, MAX_STACKED), kinds=_kinds)
def test_a_holder_asks_for_no_more_than_its_batch_leaves_room_for(max_stacked, kinds):
    drafts = tuple(
        Place(str(n), f"head-{n}", n, kind) for n, kind in enumerate(kinds, 1)
    )
    queue = QueueState(Place("99", "head-99", kind=Kind.K8S), Asks.MEMBERS, drafts)
    assert len(queue_machine.schedule(queue, max_stacked)) <= max_stacked - 1


_prs = st.sampled_from(["10", "20", "30", "40"])
_commits = st.sampled_from(["c1", "c2"])
_heads = st.sampled_from(["head-20", "head-21"])
_failed = st.builds(
    FailedStart,
    _commits,
    _heads,
    st.integers(1, START_TRIES + 1),
    st.sampled_from(["", "tree"]),
)


@given(
    kind=st.sampled_from(Kind),
    ahead=st.lists(_prs, max_size=3).map(tuple),
    places=st.lists(st.tuples(_prs, st.integers(0, 50)), max_size=3),
    jobs=st.integers(0, 30),
    tip=_commits,
    failed_start=_failed | st.none(),
)
def test_a_waiting_draft_is_granted_next_or_told_the_rule_that_withholds_it(
    kind, ahead, places, jobs, tip, failed_start
):
    queue = QueueState(
        Place("20", "head-20", 20, kind),
        Asks.NEXT,
        tuple(Place(pr, f"head-{pr}", ticket) for pr, ticket in places),
        ahead=ahead,
        tip=tip if ahead else "",
        jobs=jobs,
        failed_start=failed_start,
    )
    grants = queue_machine.schedule(queue)
    assert grants == [Next()] or (
        len(grants) == 1 and isinstance(grants[0], Withheld)
    ), grants


@given(
    tip=st.sampled_from(["", "c1", "c2"]),
    places=st.lists(
        st.tuples(st.integers(0, 50), st.sampled_from(["", "c1", "c2"])), max_size=4
    ),
)
def test_next_passes_over_exactly_the_older_drafts_whose_heads_conflict_on_the_tip(
    tip, places
):
    """A place that names no conflict is never passed over, even beside an empty tip."""
    others = tuple(
        Place(str(100 + n), f"head-{n}", ticket, Kind.K8S, conflicts_on=on)
        for n, (ticket, on) in enumerate(places)
    )
    queue = QueueState(
        Place("20", "head-20", 20, Kind.K8S),
        Asks.NEXT,
        others,
        ahead=("10",),
        tip=tip,
        jobs=0,
    )
    older = [
        p
        for p in others
        if (p.ticket, p.pr) < (20, "20")
        and (p.conflicts_on == "" or p.conflicts_on != tip)
    ]
    first = min(older, key=lambda p: (p.ticket, p.pr), default=None)
    expected = Withheld(NextRule.OLDER_TICKET, first) if first else Next()
    assert queue_machine.schedule(queue) == [expected]


@given(tip=_commits, head=_heads, failed_start=_failed)
def test_a_draft_is_withheld_next_after_its_tries_or_a_conflict_on_this_tip_and_head(
    tip, head, failed_start
):
    queue = QueueState(
        Place("20", head, 20, Kind.K8S),
        Asks.NEXT,
        (),
        ahead=("10",),
        tip=tip,
        jobs=0,
        failed_start=failed_start,
    )
    here = (failed_start.tip, failed_start.head) == (tip, head)
    if here and failed_start.conflict_tree:
        expected = Withheld(NextRule.CONFLICTS)
    elif here and failed_start.tries >= START_TRIES:
        expected = Withheld(NextRule.START_FAILED)
    else:
        expected = Next()
    assert queue_machine.schedule(queue) == [expected]


_AN_HOUR = queue_machine.BULK_BEHIND_NS


@given(
    bulk_asked=st.integers(1, 10 * _AN_HOUR),
    after=st.integers(-2 * _AN_HOUR, 2 * _AN_HOUR),
)
def test_a_single_task_landing_goes_first_unless_a_bulk_one_asked_an_hour_before_it(
    bulk_asked, after
):
    single = Place("1", ticket=max(1, bulk_asked + after))
    bulk = Place("2", ticket=bulk_asked, bulk=True)
    takes = queue_machine.schedule(QueueState(single, Asks.TURN, (bulk,)))
    yields = queue_machine.schedule(QueueState(bulk, Asks.TURN, (single,)))
    first = single.ticket - bulk.ticket <= _AN_HOUR
    assert (takes, yields) == (([Turn()], []) if first else ([], [Turn()]))


@given(tickets=st.lists(st.integers(1, 10 * _AN_HOUR), min_size=2, max_size=2))
def test_two_landings_of_one_lane_keep_the_order_they_asked_in(tickets):
    for bulk in (False, True):
        older, younger = (
            Place(pr, ticket=t, bulk=bulk)
            for pr, t in zip("12", sorted(tickets), strict=True)
        )
        assert queue_machine.schedule(QueueState(older, Asks.TURN, (younger,))) == [
            Turn()
        ]


@given(lanes=st.lists(st.booleans(), max_size=8), holder_bulk=st.booleans())
def test_a_single_task_holder_stacks_no_bulk_draft_and_a_bulk_one_stacks_either(
    lanes, holder_bulk
):
    drafts = tuple(
        Place(str(n), f"head-{n}", n, Kind.K8S, bulk=bulk)
        for n, bulk in enumerate(lanes, 1)
    )
    holder = Place("99", "head-99", kind=Kind.K8S, bulk=holder_bulk)
    stacked = [
        g.place
        for g in queue_machine.schedule(QueueState(holder, Asks.MEMBERS, drafts))
        if isinstance(g, Stack)
    ]
    room = MAX_STACKED - 1
    if holder_bulk:
        assert len(stacked) == min(len(drafts), room)
    else:
        assert stacked == [d for d in drafts if not d.bulk][:room]
