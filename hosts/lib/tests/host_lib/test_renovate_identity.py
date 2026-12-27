import pytest
import renovate_identity


@pytest.mark.parametrize("login", ["app/renovate", "renovate[bot]"])
def test_both_of_githubs_spellings_identify_renovate(login):
    assert renovate_identity.is_renovate({"login": login, "is_bot": True})


@pytest.mark.parametrize(
    "account",
    [
        {"login": "DanielH2018"},
        {"login": "renovate"},
        {"login": "app/renovate-bot"},
        {},
        None,
    ],
)
def test_any_other_account_or_a_missing_one_is_not_renovate(account):
    assert not renovate_identity.is_renovate(account)


def test_a_renovate_branch_pushed_by_anyone_else_is_not_renovate():
    pr = renovate_identity.RenovatePR.from_gh(
        {"number": 8, "author": {"login": "renovate-fan"}, "headRefName": "renovate/a"}
    )
    assert pr.on_renovate_branch and not pr.is_renovate


def test_a_rest_pull_request_names_the_same_author_and_branch():
    pr = {
        "number": 8,
        "user": {"login": "renovate[bot]"},
        "head": {"ref": "renovate/a"},
    }
    parsed = renovate_identity.RenovatePR.from_rest(pr)
    assert parsed.is_renovate and parsed.on_renovate_branch
    with pytest.raises(renovate_identity.PayloadError):
        renovate_identity.RenovatePR.from_rest({**pr, "head": None})


@pytest.mark.parametrize(
    "pr",
    [
        {"author": {"login": "app/renovate"}, "headRefName": "renovate/a"},
        {"number": 9},
    ],
)
def test_a_payload_with_no_number_or_no_head_branch_is_refused(pr):
    with pytest.raises(renovate_identity.PayloadError):
        renovate_identity.RenovatePR.from_gh(pr)
