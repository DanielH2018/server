"""The gh argv a claim or a release plans, and what a claim and a backlog refuse."""

from dataclasses import replace
from datetime import date

import pytest
from _findings_fakes import operator_comment, typed

from dev.findings_lib.issue_model import Issue, IssueState, claim_comment
from dev.findings_lib.milestone import description_for
from dev.findings_lib.plans import (
    ClaimRefused,
    plan_claim,
    plan_milestone_add,
    plan_release,
)

WT = "worktree-issue-1132"
TODAY = date(2026, 9, 11)
FOCUS = "Opt-in milestones"
PROJECT = "Backup hardening"
LEAD = "worktree-backup-lead"
PROJECT_MILESTONE = {
    "title": PROJECT,
    "number": 9,
    "description": description_for(LEAD, project=True),
}


def _issue(number=1132, labels=(), comments=(), milestone=None, fields=None):
    """One issue, always carrying `claude` — `plan_claim` refuses one without it."""
    return typed(
        {
            "number": number,
            "title": "t",
            "state": "OPEN",
            "body": "",
            "labels": [{"name": n} for n in ("claude", *labels)],
            "comments": [operator_comment(b) for b in comments],
            "blockedBy": {"nodes": []},
            "milestone": milestone,
            "fields": fields,
        }
    )


def _claim(issue: Issue, today: date = TODAY, milestone: str | None = None):
    return plan_claim(
        issue,
        worktree=WT,
        session=None,
        when="t",
        today=today,
        milestone=milestone,
        open_milestones=frozenset(),
    )


def test_claiming_a_deferred_issue_is_refused_until_its_not_before_date():
    issue = _issue(fields={"Not Before": "2026-09-12"})
    with pytest.raises(ClaimRefused) as exc:
        _claim(issue)
    assert "deferred until 2026-09-12" in exc.value.reason
    assert "defer 1132 --clear" in exc.value.reason
    assert _claim(issue, today=date(2026, 9, 12))


def test_claiming_an_issue_outside_the_register_is_refused():
    """`claims`, `reap` and `next` read only `claude` issues, so none would see the claim."""
    with pytest.raises(ClaimRefused) as exc:
        _claim(replace(_issue(number=3), labels=frozenset()))
    assert "claude" in exc.value.reason


def test_reclaiming_an_issue_missing_from_its_session_milestone_repairs_it():
    issue = _issue(comments=[claim_comment(WT, None, "t")])
    edit = ["issue", "edit", "1132", "--milestone", FOCUS]
    assert _claim(issue, milestone=FOCUS) == [edit]


def test_releasing_keeps_the_issue_in_a_project_milestone():
    issue = _issue(
        comments=[claim_comment(LEAD, None, "t")], milestone=PROJECT_MILESTONE
    )
    plans = plan_release(issue, worktree=LEAD, when="t", reason="batch failed")
    assert [p[:2] for p in plans] == [["issue", "comment"]]


@pytest.mark.parametrize(
    ("issue", "reason"),
    [
        (replace(_issue(), state=IssueState.CLOSED), "closed"),
        (replace(_issue(), labels=frozenset()), "not in the register"),
        (_issue(comments=[claim_comment(WT, None, "t")]), f"claimed by `{WT}`"),
    ],
    ids=["closed", "outside-the-register", "claimed"],
)
def test_a_backlog_refuses_an_issue_nobody_could_pick_up_from_it(issue, reason):
    with pytest.raises(ClaimRefused, match=reason):
        plan_milestone_add(issue, PROJECT_MILESTONE, frozenset())
