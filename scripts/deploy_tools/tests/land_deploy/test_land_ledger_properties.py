"""Which `next` action a landing's state record names, over drawn verdicts, causes and merges.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_ledger_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.ledger import Ledger
from deploy_tools.land_lib.outcome import Cause, Next, Verdict, next_action

_CAUSE = st.sampled_from(["", *sorted(Cause)])
_RC = st.integers(min_value=0, max_value=255)
# The landing's clock, whose zero is a real reading.
_AT = st.floats(min_value=0, allow_infinity=False)


@given(cause=_CAUSE, rc=_RC, merged=st.none() | _AT)
def test_a_landing_with_no_verdict_needs_a_rerun_exactly_when_it_merged(
    cause, rc, merged
):
    ending = Ledger(pr="7", t_start=0.0, t_merged=merged, cause=cause).ending(rc)
    assert ending.next == ("" if merged is None else Next.RERUN)


@given(
    verdict=st.sampled_from(sorted(Verdict)),
    cause=_CAUSE,
    rc=_RC,
    merged=st.none() | _AT,
)
def test_a_verdict_names_its_own_next_action_whether_or_not_the_pr_merged(
    verdict, cause, rc, merged
):
    ledger = Ledger(pr="7", t_start=0.0, t_merged=merged, verdict=verdict, cause=cause)
    assert ledger.ending(rc).next == next_action(verdict, cause, rc)
