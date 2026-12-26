"""The drafts `queue_machine.schedule` stacks, and who takes the turn, over every queue.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_queue_schedule_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_machine import MAX_STACKED
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Kind,
    Place,
    QueueState,
    Stack,
    Turn,
)

_kinds = st.lists(st.sampled_from([*Kind, None]), max_size=10)


@given(max_stacked=st.integers(1, MAX_STACKED), kinds=_kinds)
def test_a_holder_asks_for_no_more_than_its_batch_leaves_room_for(max_stacked, kinds):
    drafts = tuple(
        Place(str(n), f"head-{n}", n, kind) for n, kind in enumerate(kinds, 1)
    )
    queue = QueueState(Place("99", "head-99", kind=Kind.K8S), Asks.MEMBERS, drafts)
    assert len(queue_machine.schedule(queue, max_stacked)) <= max_stacked - 1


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
