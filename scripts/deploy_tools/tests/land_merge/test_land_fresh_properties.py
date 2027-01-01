"""A renewed landing's ledger starts where it stood at the renewal.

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
    batch=st.none() | _SECONDS,
    batched=st.none() | _SECONDS,
    renewed_at=_SECONDS,
)
def test_a_renewed_ledger_holds_the_elapsed_time_and_waits_so_far(
    elapsed, turn_wait, batch, batched, renewed_at
):
    before = Ledger(
        pr="7",
        t_start=0.0,
        turn_wait=turn_wait,
        batch=batch,
        batched=batched,
    )
    renewed = Ledger(pr="7", t_start=float(renewed_at))
    with pytest.MonkeyPatch.context() as m:
        m.setenv(fresh.LEDGER_ENV, fresh.ledger_so_far(before, float(elapsed)))
        fresh.inherit_ledger(renewed)
    assert (renewed.inherited_s, renewed.t_start) == (elapsed, renewed_at)
    assert (
        renewed.turn_wait,
        renewed.batch,
        renewed.batched,
    ) == (turn_wait, batch, batched)


@given(elapsed=_SECONDS, merged_ago=st.none() | _SECONDS, renewed_at=_SECONDS)
def test_a_renewed_landing_stopped_at_its_start_needs_a_rerun_exactly_when_it_saw_the_merge(
    elapsed, merged_ago, renewed_at
):
    merged = None if merged_ago is None else float(elapsed - merged_ago)
    before = Ledger(pr="7", t_start=0.0, t_merged=merged)
    renewed = Ledger(pr="7", t_start=float(renewed_at))
    with pytest.MonkeyPatch.context() as m:
        m.setenv(fresh.LEDGER_ENV, fresh.ledger_so_far(before, float(elapsed)))
        fresh.inherit_ledger(renewed)
    assert renewed.t_merged == (None if merged_ago is None else renewed_at - merged_ago)
    assert renewed.ending(1).next == ("" if merged_ago is None else Next.RERUN)
