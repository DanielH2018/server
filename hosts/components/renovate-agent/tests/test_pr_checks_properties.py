"""The dotfiles lander reads an approval as land.sh does.

A host package cannot import land_lib, so `pr_checks.approved` states the rule a second time and
this holds the two equal.
"""

import pr_checks
from deploy_tools.land_lib import policy
from hypothesis import given
from hypothesis import strategies as st

HEAD, OLDER = "a" * 40, "b" * 40

_reviews = st.lists(
    st.fixed_dictionaries(
        {
            "user": st.sampled_from(
                [{"login": pr_checks.APPROVER}, {"login": "someone"}, None]
            ),
            "state": st.sampled_from(
                ["APPROVED", "CHANGES_REQUESTED", "DISMISSED", "COMMENTED"]
            ),
            "commit_id": st.sampled_from([HEAD, OLDER]),
            "submitted_at": st.sampled_from(["2026-12-26", "2026-12-27"]),
        }
    ),
    max_size=5,
)


@given(reviews=_reviews)
def test_both_landers_rule_alike_on_an_approval(reviews):
    problem = policy.approval_problem(reviews, pr_checks.APPROVER, HEAD)
    assert pr_checks.approved(reviews, HEAD) == (problem == "")
