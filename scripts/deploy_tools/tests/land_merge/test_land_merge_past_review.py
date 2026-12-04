"""--arm-merge and --await-merge on a PR that land.sh merges directly.

arm_merge never arms GitHub's auto-merge, and await_merge merges the PR through the REST
endpoint once await_ci reads its head green, pinned to that head. Each behaviour is tested against its counterpart: a PR left for a direct merge against
one only polled, a green head against a pending one, and a merge GitHub accepts against one
it refuses.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_merge_past_review.py
"""

import pytest

from _land_fakes import Fakes
from deploy_tools.land_lib import merge
from deploy_tools.land_lib.outcome import Outcome

_REVIEW_BOUND = {
    "state": "OPEN",
    "title": "Bump vale to 3.19.0",
    "body": "Closes #12\n",
    "reviewDecision": "REVIEW_REQUIRED",
}


def _wait(states: list[str]):
    return [
        {"state": s, "mergeable": m, "headRefOid": h}
        for s, m, h in (x.split() for x in states)
    ]


# Every decision takes the direct merge: an armed auto-merge once left an approved agent PR BLOCKED.
EVERY_DECISION = pytest.mark.parametrize("review", ["", "REVIEW_REQUIRED", "APPROVED"])


@EVERY_DECISION
def test_every_pr_is_left_for_a_direct_merge(landing, review):
    """No PR is armed for auto-merge, which would merge whatever head is green, not the checked one."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {
                    **_REVIEW_BOUND,
                    "reviewDecision": review,
                }
            }
        ),
        arm_merge=True,
        await_merge=True,
    )
    merge.arm_merge(ln)
    assert not [c for c in calls if c[0] == "gh"]
    assert ln.direct_merge_subject == "Bump vale to 3.19.0"


@EVERY_DECISION
def test_a_direct_merge_dies_without_await_merge(landing, review):
    """Nothing else in the run would merge it, so leaving it unarmed would end silently."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {
                    **_REVIEW_BOUND,
                    "reviewDecision": review,
                }
            }
        ),
        arm_merge=True,
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1
    assert not [c for c in calls if c[0] == "gh"]
    # --await-merge alone only polls; the direct merge needs arm_merge in the same run.
    assert "re-run with both --arm-merge --await-merge" in exc.value.error


def test_a_pr_with_changes_requested_is_refused_before_any_merge(landing):
    """Someone asked for this PR to change, so no merge call is made."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,title,body,reviewDecision": {
                    **_REVIEW_BOUND,
                    "reviewDecision": "CHANGES_REQUESTED",
                }
            }
        ),
        arm_merge=True,
        await_merge=True,
    )
    with pytest.raises(Outcome) as exc:
        merge.arm_merge(ln)
    assert exc.value.rc == 1 and "changes requested" in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]
    assert not ln.direct_merge_subject


def _left_for_a_direct_merge(landing, states, ci, merge_rc=(0,), commits=(), body=""):
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,mergeable,headRefOid": _wait(states),
                "body,commits": {"body": body, "commits": list(commits)},
            },
            await_ci=ci,
            gh_merge_rc=list(merge_rc),
        )
    )
    ln.direct_merge_subject = "Bump vale to 3.19.0"
    return ln, calls


def test_a_review_bound_pr_merges_directly_once_its_head_is_green(landing):
    ln, calls = _left_for_a_direct_merge(
        landing,
        ["OPEN MERGEABLE aaaa", "OPEN MERGEABLE bbbb", "MERGED MERGEABLE bbbb"],
        [(75, "pending"), (0, "CI green")],
    )
    merge.await_merge(ln)
    assert [c[1] for c in calls if c[0] == "gh"] == [
        (
            "api",
            "-X",
            "PUT",
            "repos/{owner}/{repo}/pulls/999/merge",
            "-f",
            "merge_method=squash",
            "-f",
            "sha=bbbb",
            "-f",
            "commit_title=Bump vale to 3.19.0",
        )
    ]


def test_a_pr_not_left_for_a_direct_merge_is_only_polled(landing):
    """--await-merge without --arm-merge waits for a merge made some other way."""
    ln, calls = landing(
        Fakes(
            gh_views={
                "state,mergeable,headRefOid": _wait(
                    ["OPEN MERGEABLE aaaa", "MERGED MERGEABLE aaaa"]
                )
            }
        )
    )
    merge.await_merge(ln)
    assert not [c for c in calls if c[0] == "gh"]


def test_a_refused_direct_merge_keeps_the_wait_going(landing):
    """A required check await_ci does not read, still running, refuses the merge for a poll."""
    ln, calls = _left_for_a_direct_merge(
        landing,
        ["OPEN MERGEABLE aaaa", "OPEN MERGEABLE aaaa", "MERGED MERGEABLE aaaa"],
        [(0, "CI green")],
        merge_rc=(1, 0),
    )
    merge.await_merge(ln)
    assert len([c for c in calls if c[0] == "gh"]) == 2


def test_a_disarmed_gate_ends_a_direct_merge_wait_naming_it(landing):
    """A direct merge fires only on await_ci's green, which a disarmed gate never gives."""
    ln, calls = _left_for_a_direct_merge(
        landing, ["OPEN MERGEABLE aaaa"], [(2, "await_ci: no required CI contexts")]
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.rc == 1 and exc.value.verdict == "refused"
    assert "disarmed" in exc.value.error and "REQUIRED_CONTEXTS" in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]


# Two commits, each declaring one object, as a PR that removes a route and a ClusterRole does.
_DECLARING = [
    {
        "messageHeadline": "Drop the local route",
        "messageBody": "Removes-Object: IngressRoute/homelab/bento-pdf",
    },
    {
        "messageHeadline": "Drop the reader role",
        "messageBody": "Why.\n\nremoves-object: ClusterRole//bento-reader",
    },
]


def _merge_fields(landing, commits):
    ln, calls = _left_for_a_direct_merge(
        landing,
        ["OPEN MERGEABLE aaaa", "MERGED MERGEABLE aaaa"],
        [(0, "CI green")],
        commits=commits,
    )
    merge.await_merge(ln)
    (merge_call,) = [c[1] for c in calls if c[0] == "gh"]
    return [arg for arg in merge_call if "=" in arg]


def test_a_merge_with_no_removes_object_line_sends_no_body(landing):
    fields = _merge_fields(
        landing, [{"messageHeadline": "Bump vale", "messageBody": "No object."}]
    )
    assert not [f for f in fields if f.startswith("commit_message=")]


def test_a_merge_copies_every_removes_object_line_into_the_body(landing):
    """Whatever the repo's squash default, both lines end the body as trailers."""
    fields = _merge_fields(landing, _DECLARING)
    (body,) = [
        f.removeprefix("commit_message=")
        for f in fields
        if f.startswith("commit_message=")
    ]
    assert body.startswith("* Drop the local route\n\nRemoves-Object: ")
    assert body.endswith(
        "\n\nRemoves-Object: ClusterRole//bento-reader\n"
        "Removes-Object: IngressRoute/homelab/bento-pdf\n"
    )


def test_a_commit_pushed_after_arming_that_would_close_an_issue_stops_the_merge(
    landing,
):
    """The squash takes every commit on the CI-checked head, not the ones --arm-merge read."""
    stray = {
        "messageHeadline": "Drop the role",
        "messageBody": "The PR that\ncloses #5 removes the role.",
    }
    ln, calls = _left_for_a_direct_merge(
        landing,
        ["OPEN MERGEABLE aaaa", "MERGED MERGEABLE aaaa"],
        [(0, "CI green")],
        commits=[stray],
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.rc == 1
    assert (
        "commit Drop the role: The PR that closes #5 removes the role."
        in exc.value.error
    )
    assert not [c for c in calls if c[0] == "gh"]


def test_a_body_edited_after_arming_that_would_close_an_issue_stops_the_merge(landing):
    """GitHub reads the body at the merge, not the one --arm-merge read."""
    ln, calls = _left_for_a_direct_merge(
        landing,
        ["OPEN MERGEABLE aaaa", "MERGED MERGEABLE aaaa"],
        [(0, "CI green")],
        body="Filed for later. The PR that closes #5 removes the role.\n",
    )
    with pytest.raises(Outcome) as exc:
        merge.await_merge(ln)
    assert exc.value.rc == 1
    assert "body: Filed for later. The PR that closes #5" in exc.value.error
    assert not [c for c in calls if c[0] == "gh"]
