"""Properties of `next_action`, the reader that turns a landing's end into its `NEXT` row.

`next_action` is total: it never raises for any verdict, cause and exit code, because
`result_line` calls it just above the `VERDICT:` line. It returns None only for a landing that
named no verdict. A cause the table does not name decides nothing, so it reads as no cause.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_outcome_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.outcome import NEXT, Cause, Next, Verdict, next_action

_TABLE_CAUSES = frozenset(c for _, c in NEXT if isinstance(c, str))
_causes = st.one_of(st.sampled_from(list(Cause)), st.text())
_rcs = st.integers(min_value=-(2**31), max_value=2**31)


@given(st.one_of(st.none(), st.sampled_from(list(Verdict))), _causes, _rcs)
def test_next_action_names_a_row_exactly_when_the_landing_named_a_verdict(
    verdict, cause, rc
):
    action = next_action(verdict, cause, rc)
    assert (action is None) == (verdict is None)
    assert action is None or isinstance(action, Next)


@given(
    st.sampled_from(list(Verdict)),
    st.text().filter(lambda c: c not in _TABLE_CAUSES),
    _rcs,
)
def test_a_cause_the_table_does_not_name_reads_as_no_cause(verdict, cause, rc):
    assert next_action(verdict, cause, rc) == next_action(verdict, "", rc)
