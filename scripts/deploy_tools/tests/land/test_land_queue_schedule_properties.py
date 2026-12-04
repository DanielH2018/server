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
_failed = st.builds(FailedStart, _commits, _heads, st.integers(1, START_TRIES + 1))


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


@given(tip=_commits, head=_heads, failed_start=_failed)
def test_a_draft_is_withheld_next_only_after_its_tries_on_this_tip_and_head(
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
    held = (failed_start.tip, failed_start.head) == (tip, head) and (
        failed_start.tries >= START_TRIES
    )
    expected = Withheld(NextRule.START_FAILED) if held else Next()
    assert queue_machine.schedule(queue) == [expected]
