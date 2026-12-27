"""The two settings a lander sets after its own checks: the head it read and an approval.

renovate-agent's lander runs its floor check before land.sh, so land.sh must merge exactly the
head that check read, and must need the operator's approval whenever the check says so.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_policy_caller_checked.py
"""

import pytest

from deploy_tools.land_lib import merge
from deploy_tools.land_lib.options import (
    APPROVER_ENV,
    REQUIRE_APPROVAL_ENV,
    parse_args,
)
from deploy_tools.land_lib.outcome import Outcome
from lib.exit_codes import LAND_FAILED, LAND_NEEDS_APPROVAL
from test_land_policy import APPROVER, HEAD, _fakes, _review


def _arm(landing, fakes, **opts):
    ln, calls = landing(fakes, arm_merge=True, await_merge=True, **opts)
    merge.arm_merge(ln)
    return ln, calls


def test_the_head_the_caller_checked_is_pinned(landing):
    ln, _ = _arm(landing, _fakes(), require_head=HEAD)
    assert ln.pinned_head == HEAD


def test_a_head_other_than_the_one_the_caller_checked_is_refused(landing):
    with pytest.raises(Outcome) as exc:
        _arm(landing, _fakes(), require_head="d" * 40)
    assert "not the dddddddd the caller checked" in exc.value.error


def test_a_required_approval_of_the_head_lands(landing):
    fakes = _fakes(pr_reviews=[_review("APPROVED")])
    ln, _ = _arm(landing, fakes, require_approval=True, approver=APPROVER)
    assert ln.pinned_head == HEAD


@pytest.mark.parametrize(
    "reviews, approver, names, cause, rc",
    [
        ([], APPROVER, "has not approved it", "needs-approval", LAND_NEEDS_APPROVAL),
        ([_review("APPROVED")], "", "no approver is set", None, LAND_FAILED),
    ],
    ids=["the approver has not approved", "no approver is set"],
)
def test_only_an_approval_the_approver_withholds_is_recorded_as_needs_approval(
    landing, reviews, approver, names, cause, rc
):
    with pytest.raises(Outcome) as exc:
        _arm(
            landing,
            _fakes(pr_reviews=reviews),
            require_approval=True,
            approver=approver,
        )
    assert "needs the operator's approval" in exc.value.error
    assert names in exc.value.error
    assert (exc.value.cause, exc.value.rc) == (cause, rc)


def test_the_environment_can_require_an_approval_of_every_landing(
    land_run, monkeypatch
):
    unset = parse_args(["--pr", "999"], "d")
    assert (unset.require_approval, unset.policy_active) == (False, False)
    monkeypatch.setenv(REQUIRE_APPROVAL_ENV, "1")
    monkeypatch.setenv(APPROVER_ENV, APPROVER)
    required = parse_args(["--pr", "999"], "d")
    assert (required.require_approval, required.policy_active) == (True, True)
    rc, out, _, calls, _ = land_run(
        ["--arm-merge", "--await-merge"], _fakes(pr_reviews=[])
    )
    assert rc == LAND_NEEDS_APPROVAL and "cause=needs-approval" in out
    assert not [c for c in calls if c[0] == "gh"], "a merge call was sent"
