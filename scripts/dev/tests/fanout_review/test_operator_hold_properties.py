"""`operator_hold.hold` over generated PR bodies.

The #11429 sentence placed anywhere in a body, in any case, holds the PR, and every reason
`hold` gives reads as an operator step. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_review/test_operator_hold_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib import operator_hold, operator_waits

SENTENCE = "Do not land this PR until the operator rules again."
_LINES = st.lists(st.text(st.characters(codec="utf-8"), max_size=40), max_size=6)


@given(_LINES, _LINES, st.sampled_from([str.lower, str.upper, str.title, str]))
def test_the_11429_sentence_anywhere_in_any_case_holds_the_pr(before, after, case):
    body = "\n".join([*before, case(SENTENCE), *after])
    held = operator_hold.hold(body)
    assert held
    assert operator_waits.reason_of(held) == "operator-step"
