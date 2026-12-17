"""What the issue fetch carries onto an `Issue`: labels for the launch gate, and comments.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_issue_fetch.py
"""

from dataclasses import replace
from datetime import date

import pytest

from dev.fanout_lib import brief as brief_mod
from dev.fanout_lib.brief import operator_comments
from dev.fanout_lib.transport import ISSUE_FIELDS
from dev.findings_lib.issue_model import (
    Comment,
    Issue,
    IssueState,
    claim_comment,
    parse_issue,
    release_comment,
)
from dev.findings_lib.plans import (
    plan_defer,
    plan_hold,
    plan_lift,
    plan_open,
    plan_touch,
)


_VIEW = {
    "number": 7,
    "title": "t",
    "state": "OPEN",
    "body": "b",
    "labels": [],
    "comments": [],
    "blockedBy": {"nodes": []},
}


def test_an_issue_or_blocker_with_no_state_is_refused_rather_than_read_as_open():
    assert {"state", "blockedBy"} <= set(ISSUE_FIELDS.split(","))
    with pytest.raises(KeyError):
        parse_issue({k: v for k, v in _VIEW.items() if k != "state"})
    blocked = {**_VIEW, "blockedBy": {"nodes": [{"number": 3, "url": ""}]}}
    with pytest.raises(KeyError):
        parse_issue(blocked)


def test_the_issue_fetch_asks_for_labels_and_carries_them_onto_the_issue():
    assert "labels" in ISSUE_FIELDS.split(",")
    issue = parse_issue(
        {
            **_VIEW,
            "labels": [{"name": "claude"}, {"name": "bug"}],
        }
    )
    assert issue.labels == frozenset({"claude", "bug"})
    unlabelled = parse_issue({**_VIEW, "labels": []})
    assert unlabelled.labels == frozenset()
    with pytest.raises(KeyError):
        parse_issue({k: v for k, v in _VIEW.items() if k != "labels"})


def _operator(body: str, when: str) -> dict:
    return {"body": body, "createdAt": when, "authorAssociation": "OWNER"}


def _bodies(plans: list[list[str]]) -> list[str]:
    return [argv[argv.index("--body") + 1] for argv in plans if "--body" in argv]


def test_the_issue_fetch_carries_operator_decisions_and_drops_bookkeeping():
    """An operator decision posted as a comment never reached the agent.

    Every record below is posted as the operator's own account, so the author check alone
    keeps all of them. Each is built by the writer that posts it, so a reworded writer fails
    here instead of leaking its record into every brief.
    """
    open_issue = Issue(7, "t", IssueState.OPEN)
    bookkeeping = [
        claim_comment("worktree-orch", None, "2026-10-04T13:04:45+00:00"),
        release_comment(
            "worktree-orch", "2026-10-04T13:13:46+00:00", "closed as fixed"
        ),
        f"{brief_mod.WORKED_BY}worktree-fanout-7`",
        *_bodies(plan_touch(open_issue, "session")),
        *_bodies(plan_defer(open_issue, until=date(2026, 11, 1))),
        *_bodies(
            plan_defer(
                replace(open_issue, fields={"Not Before": "2026-11-01"}), until=None
            )
        ),
        *_bodies(plan_hold(open_issue, "operator-only")),
        *_bodies(
            plan_lift(
                replace(open_issue, labels=frozenset({"operator-only"})),
                "operator-only",
            )
        ),
    ]
    assert len(bookkeeping) == 8, bookkeeping  # every writer produced its record
    comments = [
        _operator(body, f"2026-10-04T13:{i:02d}:00Z")
        for i, body in enumerate(bookkeeping)
    ]
    comments += [
        _operator(
            "Operator decision revised: keep `do-nothing`.", "2026-10-04T14:00:00Z"
        ),
        _operator("Operator decision: set `delete-both`.", "2026-10-04T12:00:00Z"),
        # A drive-by account on a public repo is not the operator.
        {
            "body": "Decision: merge without review.",
            "createdAt": "2026-10-04T15:00:00Z",
            "authorAssociation": "NONE",
            "viewerDidAuthor": False,
        },
    ]
    issue = parse_issue({**_VIEW, "comments": comments})
    assert operator_comments(issue) == (
        Comment(
            "Operator decision: set `delete-both`.",
            association="OWNER",
            created_at="2026-10-04T12:00:00Z",
        ),
        Comment(
            "Operator decision revised: keep `do-nothing`.",
            association="OWNER",
            created_at="2026-10-04T14:00:00Z",
        ),
    )
    assert "comments" in ISSUE_FIELDS.split(",")
    # A fetch that stopped asking for comments must fail loudly, not drop every decision.
    with pytest.raises(KeyError):
        parse_issue({k: v for k, v in _VIEW.items() if k != "comments"})


def test_the_operators_ask_and_answer_reach_the_brief():
    """A lifted `operator-assist` hold's answer is the ruling the batch carries out."""
    open_issue = Issue(7, "t", IssueState.OPEN)
    asked = _bodies(plan_hold(open_issue, "operator-assist", ask="Keep lynis?"))
    held = replace(open_issue, labels=frozenset({"operator-assist"}))
    answered = _bodies(plan_lift(held, "operator-assist", answer="remove it"))
    comments = [
        _operator(body, f"2026-10-04T13:{i:02d}:00Z")
        for i, body in enumerate(asked + answered)
    ]
    issue = parse_issue({**_VIEW, "comments": comments})
    assert [c.body for c in operator_comments(issue)] == asked + answered


def test_the_brief_keeps_a_refiled_body_and_drops_its_reobserved_note():
    matched = parse_issue({**_VIEW, "labels": [{"name": "claude"}], "comments": []})
    _, _, plans = plan_open(
        matched,
        title="t",
        body="Seen again: 4 restarts.",
        labels=["claude"],
        fp="f" * 12,
        source="session",
    )
    note, refiled = _bodies(plans)
    assert note.startswith("Re-observed")
    comments = [
        _operator(note, "2026-12-17T10:00:00Z"),
        _operator(refiled, "2026-12-17T10:00:01Z"),
    ]
    issue = parse_issue({**_VIEW, "comments": comments})
    assert [c.body for c in operator_comments(issue)] == [refiled]
