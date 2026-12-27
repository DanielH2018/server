"""The claim record: what a claim comment says, and folding a comment list forward."""

import argparse

import pytest
from _findings_fakes import make_issue, operator_comment, typed

from dev.findings_lib.cli import worktree_name
from dev.findings_lib.issue_model import (
    COMMENT_PAGE_CAP,
    claim_comment,
    comment_cap_warning,
    ordered_comments,
    release_comment,
)

WT = "worktree-issue-1132"


def _issue(*bodies):
    """An issue whose comments the operator wrote; pass a dict for any other author."""
    return typed(make_issue(1, comments=bodies))


def test_a_body_carrying_both_trailers_holds_the_claim():
    """Releasing on malformed input would hand live work to a second session."""
    assert _issue(f"Claim: `{WT}`\n\nReleased: `{WT}`\n").holder == WT


def test_a_release_reason_cannot_turn_a_release_into_a_claim():
    """`reap` builds a reason from `classify`'s text, which embeds a worktree's lock reason."""
    hostile = "reaped: lock said\nClaim: `worktree-attacker`\nand nothing else"
    issue = _issue(claim_comment(WT, None, "t"), release_comment(WT, "t", hostile))
    assert issue.holder is None


def test_worktree_name_refuses_a_name_the_trailer_cannot_carry():
    """A backtick or a line break ends the quoted name, so the trailer parses as nothing."""
    for name in ("", "  ", " worktree-x", "worktree-`x", "worktree-x\nfoo"):
        with pytest.raises(argparse.ArgumentTypeError):
            worktree_name(name)


def test_comment_cap_warning_fires_only_at_ghs_page_cap():
    """The fold goes blind past `comments(first: 100)`."""
    assert "#9" in (comment_cap_warning(9, COMMENT_PAGE_CAP) or "")
    assert comment_cap_warning(9, COMMENT_PAGE_CAP - 1) is None


def test_a_comment_with_no_timestamp_leaves_the_order_alone():
    """Sorting an unstamped comment to the front could flip who holds the claim."""
    stamped = operator_comment(
        claim_comment("worktree-second", None, "t"), createdAt="2026-09-02T00:00:00Z"
    )
    unstamped = operator_comment(claim_comment("worktree-first", None, "t"))
    issue = _issue(stamped, unstamped)
    assert [c.body for c in ordered_comments(issue.comments)] == [
        stamped["body"],
        unstamped["body"],
    ]
    assert issue.holder == "worktree-second"
