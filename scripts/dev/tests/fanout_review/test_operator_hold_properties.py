"""`operator_hold.hold` over generated PR bodies.

The #11429 sentence placed anywhere in a body, in any case, holds the PR, and every reason
`hold` gives reads as an operator step. So does a reviewer's question on a PR that another rule
holds too. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_review/test_operator_hold_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib import autoland, operator_hold, operator_waits, own_surface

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


HEAD = "a" * 40
_LANDABLE_RECORD = {
    "batch": "1345",
    "outcome": "pr",
    "reviewed": True,
    "review_error": "",
    "remaining": 0,
    "head": HEAD,
    "ci_gate": "passed",
}
_LANDABLE_PR = {
    "headRefName": "worktree-fanout-1345",
    "headRefOid": HEAD,
    "baseRefName": own_surface.BASE,
    "author": {"login": own_surface.AUTHOR},
    "body": "",
    "files": [],
    "isDraft": False,
}
_RECORD_CHANGES = st.fixed_dictionaries(
    {},
    optional={
        "outcome": st.just("needs-input"),
        "reviewed": st.just(False),
        "review_error": st.just("timed out"),
        "remaining": st.just(2),
        "head": st.sampled_from(["", "b" * 40]),
        "ci_gate": st.just("failed: pytest"),
    },
)
_PR_CHANGES = st.fixed_dictionaries(
    {},
    optional={
        "isDraft": st.just(True),
        "files": st.just([{"path": ".github/workflows/ci.yml"}]),
        "body": st.sampled_from([None, SENTENCE]),
    },
)


@given(_RECORD_CHANGES, _PR_CHANGES, st.sampled_from(["", "Rule on the grant?"]))
def test_a_pr_lands_only_when_nothing_at_all_holds_it(record, pr, ask):
    rec = {**_LANDABLE_RECORD, **record, "operator_ask": ask}
    why = autoland.problems(rec, {**_LANDABLE_PR, **pr})
    assert (why == "") is (not record and not pr and not ask)
    if ask and "outcome" not in record:
        assert why.startswith(operator_hold.REVIEW + ask)
