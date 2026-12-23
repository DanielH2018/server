"""`operator_hold.hold` over generated PR bodies.

The #11429 sentence placed anywhere in a body, in any case, holds the PR, and every reason
`hold` gives reads as an operator step. So does a reviewer's question on a PR that another rule
holds too. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_review/test_operator_hold_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib import operator_hold, operator_waits, own_surface

SENTENCE = "Do not land this PR until the operator rules again."
_LINES = st.lists(st.text(st.characters(codec="utf-8"), max_size=40), max_size=6)


@given(_LINES, _LINES, st.sampled_from([str.lower, str.upper, str.title, str]))
def test_the_11429_sentence_anywhere_in_any_case_holds_the_pr(before, after, case):
    body = "\n".join([*before, case(SENTENCE), *after])
    held = operator_hold.hold(body)
    assert held
    assert operator_waits.reason_of(held) == "operator-step"


_OTHER_HOLDS = st.sampled_from(
    [
        {"files": [{"path": ".github/workflows/ci.yml"}]},
        {"files": [{"path": "docs/x.md"}] * own_surface.FILE_CAP},
        {"headRefName": "worktree-claude+fanout-1345"},
        {"author": {"login": "someone"}},
        {"baseRefName": "other"},
    ]
)


@given(st.text(min_size=1).filter(str.strip), _OTHER_HOLDS)
def test_a_question_leads_whatever_else_holds_the_pr(ask, other):
    pr = {
        "headRefName": "worktree-fanout-1345",
        "baseRefName": own_surface.BASE,
        "author": {"login": own_surface.AUTHOR},
        "body": "",
        **other,
    }
    alone = own_surface.pr_problems(pr, "1345")
    held = own_surface.pr_problems(pr, "1345", review_ask=ask)
    assert alone
    assert held.startswith(operator_hold.REVIEW + ask.strip())
    assert alone in held
    assert operator_waits.reason_of(held) == "operator-step"
