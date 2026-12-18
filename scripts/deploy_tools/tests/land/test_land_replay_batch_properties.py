"""Properties of how the replay merges a batch's members, over generated records.

A holder whose record shows its batch's run green, because it merged a member in Merged,
whose move into Merged its own poll may record up to one poll after the holder left Merged,
merges the members up to the first whose ask did not merge and runs no draft again. That
member and the members after it land alone once the holder gives the turn back.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_batch_properties.py
"""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.options import MERGE_POLL_S
from deploy_tools.land_lib.sim import simulator
from deploy_tools.land_lib.sim.records import Ask, Landing


@given(
    merged=st.integers(1, 3),
    stopped=st.integers(1, 2),
    hold=st.integers(60, 900),
    merging=st.integers(10, 300),
    moved=st.floats(0.0, 1.0),
)
@example(merged=1, stopped=3, hold=745, merging=99, moved=0.66)
@example(merged=2, stopped=1, hold=300, merging=20, moved=1.0)
def test_a_green_run_merges_its_members_up_to_the_first_that_did_not_merge(
    merged, stopped, hold, merging, moved
):
    # 10150 holds the turn until 100 while the drafts ask; 10151 takes it at 125 and stacks
    # them all. Its record shows it merged the first `merged` of them, each recording its
    # move into Merged up to one of its polls after 10151 left Merged.
    in_merged = 125.0 + hold + moved * (merging + MERGE_POLL_S)
    members = [
        Landing(
            "daniel-box",
            str(10160 + n),
            (Ask(10.0 + n, in_merged - 10.0 - n, draft=True, merged=True),),
        )
        for n in range(merged)
    ]
    members += [
        Landing("daniel-box", str(10170 + n), (Ask(20.0 + n, 0.0, draft=True),))
        for n in range(stopped)
    ]
    holder = Ask(
        5.0,
        120.0,
        held=float(hold),
        draft=True,
        merged=True,
        lead=5.0,
        testing=hold - 10.0,
        merging_members=float(merging),
    )
    landings = [
        Landing("daniel-box", "10150", (Ask(0.0, 0.0, held=100.0),)),
        Landing("daniel-box", "10151", (holder,)),
        *members,
    ]
    day = simulator.replay(landings, simulator.POLICIES[0])
    takes = {t.pr: t for t in day.takes}
    released = takes["10151"].released
    assert takes["10151"].stacked == tuple(la.pr for la in members)
    assert released == pytest.approx(125.0 + hold + merging)
    assert len(day.merged) == 1 + merged
    alone = takes[str(10170)]
    assert released <= alone.taken < released + MERGE_POLL_S
