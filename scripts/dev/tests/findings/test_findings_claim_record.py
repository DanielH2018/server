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


# Who may write a claim trailer: this repo is PUBLIC


def test_claim_comment_omits_the_session_when_there_is_none():
    text = claim_comment("worktree-issue-1132", None, "2026-09-05T18:40Z")
    assert "Claim: `worktree-issue-1132`" in text
    assert "session" not in text


# One body carrying BOTH trailers: the claim wins

_BOTH = f"Claim: `{WT}`\n\nReleased: `{WT}`\n"


def test_a_body_carrying_both_trailers_holds_the_claim():
    """`continue` in `claim_of`'s fold is load-bearing.

    Neither `claim_comment` nor `release_comment` ever emits both trailers, so a body with
    both is malformed input. Every fail-safe in this protocol resolves ambiguity by HOLDING —
    an unattributable comment folds into nothing, an unreadable worktree keeps its claim,
    `reap` refuses on a git error — because releasing on a guess hands live work to a second
    session. See the DECIDED marker at that `continue`.
    """
    assert _issue(_BOTH).holder == WT


def test_a_release_reason_cannot_turn_a_release_into_a_claim():
    """The rejecting half: free text above the trailer is parsed too.

    `claim_of` tests `_CLAIM_RE` before `_RELEASE_RE` over the whole body, so a reason
    carrying its own `Claim:` line made a release read as a claim by whoever it named. The
    reason is not always hand-typed: `reap` builds one from `classify`'s text, which embeds
    a worktree's lock reason.
    """
    hostile = "reaped: lock said\nClaim: `worktree-attacker`\nand nothing else"
    issue = _issue(claim_comment(WT, None, "t"), release_comment(WT, "t", hostile))
    assert issue.holder is None


def test_a_release_reason_still_reaches_the_comment():
    """The accepting half: collapsing the line breaks must not drop the reason itself."""
    body = release_comment(WT, "t", "reaped: merged and clean")
    assert "reaped: merged and clean" in body
    assert _issue(claim_comment(WT, None, "t"), body).holder is None


def test_worktree_name_accepts_the_names_this_repo_writes():
    """The accepting half: every worktree name the protocol really uses."""
    for name in ("worktree-issue-1132", "worktree-issue-1132+1140", "master"):
        assert worktree_name(name) == name


def test_worktree_name_refuses_a_name_the_trailer_cannot_carry():
    """The rejecting half: each of these wrote a comment and then failed its own read-back.

    `_CLAIM_RE` captures the name between backticks, so a backtick or a line break ends the
    quoting and the trailer parses as nothing — which `cmd_claim` reported as a lost race
    against a rival that does not exist.
    """
    for name in ("", "  ", " worktree-x", "worktree-`x", "worktree-x\nfoo"):
        with pytest.raises(argparse.ArgumentTypeError):
            worktree_name(name)


def test_comment_cap_warning_fires_at_ghs_page_cap():
    """The accepting half: the fold goes blind past `comments(first: 100)`."""
    warning = comment_cap_warning(9, COMMENT_PAGE_CAP)
    assert warning is not None
    assert "#9" in warning


def test_comment_cap_warning_is_silent_below_the_cap():
    """The rejecting half: an ordinary issue must not warn, or the warning means nothing."""
    assert comment_cap_warning(9, COMMENT_PAGE_CAP - 1) is None


def test_a_comment_with_no_timestamp_leaves_the_order_alone():
    """The rejecting half: a MIXED list must not be reordered.

    Sorting on `createdAt or ""` hoists every unstamped comment to the front, which can flip
    the verdict of the one read in this protocol that must not change by accident. Fixtures
    routinely omit the field, so a mixed list is not hypothetical.
    """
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
