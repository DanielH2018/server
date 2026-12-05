"""A child landing's ledger starts where its parent's stood when it handed off.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_fresh_properties.py
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib import fresh
from deploy_tools.land_lib.ledger import Ledger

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
