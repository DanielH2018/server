"""`queue_machine.schedule` asks only for a fact the landing has not read yet.

`slots._decided`, the `batch_members` loop and the two `batch_ahead` loops answer each `Read`
by filling the field it names, and each `ReadKind` by filling that place's kind, until
`schedule` returns something else. They end only because `schedule` never asks again for a
fact they filled in. A `schedule` that did would spin a real landing, and hang the land
tests that run one, rather than fail them.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_queue_reads_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    FailedStart,
    Fact,
    Kind,
    Place,
    QueueState,
    Read,
    ReadKind,
    SerialLock,
)

FIELD = {
    Fact.HOLD: "hold",
    Fact.WINDOW: "in_window",
    Fact.BUDGET: "first_budget_left",
    Fact.LINE: "places",
    Fact.SERIAL_LOCK: "serial_lock",
    Fact.PAST_MERGE: "past_merge",
    Fact.AHEAD: "ahead",
    Fact.JOBS: "jobs",
    Fact.MASTER: "master",
}

prs = st.sampled_from(["101", "102", "103"])
trees = st.sampled_from(["", "t1", "t2"])
places = st.builds(
    Place,
    pr=prs,
    head=st.sampled_from(["", "h1"]),
    ticket=st.integers(0, 3),
    kind=st.none() | st.sampled_from(Kind),
    conflicts_on=trees,
)


def queues(asks: Asks) -> st.SearchStrategy[QueueState]:
    """Queues for one `asks`, each fact unread (None) or read, the read ones in every shape."""
    return st.builds(
        QueueState,
        me=places,
        asks=st.just(asks),
        places=st.none() | st.lists(places, max_size=5).map(tuple),
        stacked=st.booleans(),
        unfit=st.frozensets(prs, max_size=2),
        hold=st.sampled_from([None, "", "hold"]),
        in_window=st.none() | st.booleans(),
        first_budget_left=st.none() | st.integers(-2, 2),
        serial_lock=st.none() | st.sampled_from(SerialLock),
        past_merge=st.none() | st.booleans(),
        ahead=st.none() | st.lists(prs, max_size=2).map(tuple),
        tip=trees,
        ahead_red=st.booleans(),
        jobs=st.none() | st.integers(0, 25),
        holds_next=st.booleans(),
        stacked_on=trees,
        run_on=trees,
        failed_start=st.none()
        | st.builds(FailedStart, trees, st.just("h1"), st.integers(0, 3), trees),
        master=st.none() | trees,
    )


# One test per `Asks`: a draw over all four missed a re-read on the merge path in 300 examples.
@pytest.mark.parametrize("asks", Asks)
@given(data=st.data())
def test_schedule_asks_only_for_a_fact_still_unread(asks, data):
    queue = data.draw(queues(asks))
    for grant in queue_machine.schedule(queue):
        if isinstance(grant, Read):
            assert getattr(queue, FIELD[grant.fact]) is None, grant
        elif isinstance(grant, ReadKind):
            assert grant.place.kind is None, grant
