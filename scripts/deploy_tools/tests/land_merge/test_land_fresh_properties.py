"""A child landing's ledger starts where its parent's stood when it handed off.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_fresh_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib import fresh
from deploy_tools.land_lib.ledger import Ledger
from deploy_tools.land_lib.outcome import Next

_SECONDS = st.integers(min_value=0, max_value=10**6)


@given(
    elapsed=_SECONDS,
    turn_wait=st.none() | _SECONDS,
    serial_wait=_SECONDS,
    yield_wait=_SECONDS,
    batch=st.none() | _SECONDS,
    batched=st.none() | _SECONDS,
    drain_wait=_SECONDS,
    child_start=_SECONDS,
)
def test_a_child_ledger_holds_its_parents_elapsed_time_and_waits(
    elapsed, turn_wait, serial_wait, yield_wait, batch, batched, drain_wait, child_start
):
    parent = Ledger(
        pr="7",
        t_start=0.0,
        turn_wait=turn_wait,
        serial_wait=serial_wait,
        yield_wait=yield_wait,
        batch=batch,
        batched=batched,
        drain_wait=drain_wait,
    )
    child = Ledger(pr="7", t_start=float(child_start))
    with pytest.MonkeyPatch.context() as m:
        m.setenv(fresh.LEDGER_ENV, fresh.parent_ledger(parent, float(elapsed)))
        fresh.inherit_ledger(child)
    assert (child.inherited_s, child.t_start) == (elapsed, child_start)
    assert (
        child.turn_wait,
        child.serial_wait,
        child.yield_wait,
        child.batch,
        child.batched,
        child.drain_wait,
    ) == (turn_wait, serial_wait, yield_wait, batch, batched, drain_wait)


@given(elapsed=_SECONDS, merged_ago=st.none() | _SECONDS, child_start=_SECONDS)
def test_a_child_stopped_at_its_start_needs_a_rerun_exactly_when_its_parent_saw_the_merge(
    elapsed, merged_ago, child_start
):
    merged = None if merged_ago is None else float(elapsed - merged_ago)
    parent = Ledger(pr="7", t_start=0.0, t_merged=merged)
    child = Ledger(pr="7", t_start=float(child_start))
    with pytest.MonkeyPatch.context() as m:
        m.setenv(fresh.LEDGER_ENV, fresh.parent_ledger(parent, float(elapsed)))
        fresh.inherit_ledger(child)
    assert child.t_merged == (None if merged_ago is None else child_start - merged_ago)
    assert child.ending(1).next == ("" if merged_ago is None else Next.RERUN)
