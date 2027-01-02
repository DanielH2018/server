"""`claim` against an issue somebody else already holds: reap a stale claim, refuse a live one.

`next` offers an issue whose claim is stale, so a `claim` that refused it would leave the issue
offered and unclaimable.

Run: uv run pytest scripts/dev/tests/findings/test_findings_claim_reap_then_claim.py
"""

import json

import pytest

from _findings_fakes import Fakes, build_tools, facts, make_issue

from dev.findings import main
from dev.findings_lib.issue_model import claim_comment
from lib.worktrees import Worktree

MINE = "worktree-mine"
OTHER = "worktree-issue-1132"

# MINE is held by a live session, else the stale-at-birth guard refuses every test for an unrelated
# reason.
MINE_TREE = Worktree(
    path="/w/mine", head="abc1234", branch=MINE, locked=True, lock_reason="held"
)


def _tree(branch=OTHER):
    return Worktree(
        path=f"/w/{branch}", head="abc1234", branch=branch, locked=False, lock_reason=""
    )


def _facts(*trees, **kwargs):
    """`facts(...)` with `MINE_TREE` always present, so only `OTHER`'s state varies."""
    return facts([MINE_TREE, *trees], **kwargs)


# `OTHER` has no worktree, so its claim is stale. Git itself worked (`ok=True`).
STALE = _facts()


def _held_by_other(number=1132):
    return make_issue(number, comments=[claim_comment(OTHER, "t")])


def test_claim_reaps_a_stale_claim_and_then_takes_the_issue(capsys):
    issue = _held_by_other()
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=STALE))
    assert main(["claim", "1132", "--worktree", MINE], tools) == 0
    out = capsys.readouterr().out
    assert f"reaped stale claim by `{OTHER}`" in out
    assert f"#1132 claimed by `{MINE}`" in out
    # The release comes first, so the claim lands on an issue nobody holds.
    released = next(
        i for i, c in enumerate(calls.gh) if f"Released: `{OTHER}`" in " ".join(c)
    )
    claimed = next(
        i for i, c in enumerate(calls.gh) if f"Claim: `{MINE}`" in " ".join(c)
    )
    assert released < claimed


def test_claim_still_refuses_a_live_claim(capsys):
    """A dirty worktree still holds it."""
    issue = _held_by_other()
    tools, calls = build_tools(
        Fakes(issues=[issue], view=issue, worktree_facts=_facts(_tree(), dirty=True))
    )
    assert main(["claim", "1132", "--worktree", MINE], tools) == 3
    assert f"already claimed by `{OTHER}`" in capsys.readouterr().err
    assert not any("Released: `" in a for c in calls.gh for a in c)
    assert not any(f"Claim: `{MINE}`" in a for c in calls.gh for a in c)


@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]], ids=["real", "dry-run"])
def test_claim_keeps_a_stale_claim_on_an_issue_it_then_refuses(capsys, dry_run):
    issue = _held_by_other()
    issue["blockedBy"] = {"nodes": [{"number": 5, "state": "OPEN", "url": "u"}]}
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=STALE))
    assert main(["claim", "1132", "--worktree", MINE, *dry_run], tools) == 3
    assert "#1132 refused: blocked by" in capsys.readouterr().err
    assert calls.gh == []


def test_claim_leaves_a_session_that_started_after_the_first_read(capsys):
    issue = _held_by_other()
    reads = iter([STALE(), _facts(_tree(), dirty=True)()])
    tools, calls = build_tools(
        Fakes(issues=[issue], view=issue, worktree_facts=lambda: next(reads))
    )
    assert main(["claim", "1132", "--worktree", MINE], tools) == 3
    assert not any("Released: `" in a for c in calls.gh for a in c)


def test_reap_reads_the_issues_before_the_worktrees():
    """A session that claims between the two reads then never shows as a claim with no tree."""
    issue = _held_by_other()
    tools, calls = build_tools(Fakes())

    def facts_after_the_issues():
        assert any(c[:2] == ["issue", "list"] for c in calls.gh_json)
        return STALE()

    tools, calls = build_tools(
        Fakes(issues=[issue], worktree_facts=facts_after_the_issues)
    )
    assert main(["reap"], tools) == 0


def test_claim_does_not_reap_when_the_git_read_fails(capsys):
    """A failed git read must not read as "every worktree is gone"."""
    issue = _held_by_other()
    tools, calls = build_tools(
        Fakes(issues=[issue], view=issue, worktree_facts=_facts(ok=False))
    )
    assert main(["claim", "1132", "--worktree", MINE], tools) == 3
    captured = capsys.readouterr()
    assert f"already claimed by `{OTHER}`" in captured.err
    assert "read failed" in captured.err
    assert not any("Released: `" in a for c in calls.gh for a in c)


def test_reclaiming_an_issue_this_worktree_holds_exits_0_and_posts_nothing(capsys):
    """`place launch` re-claims what its worktree already holds, and drops an issue refused."""
    issue = make_issue(1132, comments=[claim_comment(MINE, "t")])
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=STALE))
    assert main(["claim", "1132", "--worktree", MINE], tools) == 0
    assert f"already claimed by `{MINE}`" in capsys.readouterr().out
    assert calls.gh == []


def test_claim_refuses_rather_than_reaps_an_operator_claim_read_by_the_agent_user(
    monkeypatch, capsys
):
    """From the agent user's side: no worktree here, and still held."""
    monkeypatch.setenv("CLAUDE_WORKTREE_PREFIX", "claude")
    issue = _held_by_other()
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=STALE))
    assert main(["claim", "1132", "--worktree", MINE], tools) == 3
    assert not any(f"Released: `{OTHER}`" in " ".join(c) for c in calls.gh)

    tools, _calls = build_tools(Fakes(issues=[issue], worktree_facts=STALE))
    capsys.readouterr()
    assert main(["next", "--json"], tools) == 0
    assert json.loads(capsys.readouterr().out) == []
