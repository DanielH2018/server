"""The claim, release, claims and reap subcommands, driven through main()."""

import json

import pytest
from _findings_fakes import (
    Fakes,
    build_tools,
    facts,
    live_worktree,
    make_issue,
)

from dev.findings import main
from dev.findings_lib.issue_model import claim_comment
from dev.findings_lib.milestone import description_for
from lib.worktrees import Worktree

WT = "worktree-issue-1132"

STALE = facts()
LIVE = live_worktree(WT)


def test_claim_files_the_issue_under_the_branch_milestone():
    issue = make_issue(1132)
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            worktree_facts=LIVE,
            milestone_titles={WT: "Opt-in milestones"},
        )
    )
    assert main(["claim", "1132", "--worktree", WT], tools) == 0
    assert calls.milestones == [(WT, "DanielH2018/server")]
    assert calls.gh[-1][-2:] == ["--milestone", "Opt-in milestones"]


def test_reap_closes_the_milestone_of_a_gone_worktree_and_keeps_a_live_ones():
    tools, calls = build_tools(
        Fakes(worktree_facts=LIVE, open_milestones=[WT, "worktree-gone"])
    )
    assert main(["reap"], tools) == 0
    assert calls.milestone_closes == [
        ("DanielH2018/server", {WT: True, "worktree-gone": False})
    ]


def _released(calls, number: str) -> bool:
    return any(
        c[:3] == ["issue", "comment", number] and "Released: `" in c[4]
        for c in calls.gh
    )


def test_claim_refuses_a_held_issue_and_exits_3(capsys):
    issue = make_issue(1132, labels=["operator-assist"])
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=LIVE))
    assert main(["claim", "1132", "--worktree", WT], tools) == 3
    assert not any(c[:2] == ["issue", "comment"] for c in calls.gh)
    assert "operator-assist" in capsys.readouterr().err


def test_claim_takes_every_issue_it_can_and_still_exits_3_on_a_refusal():
    good, bad = make_issue(1132), make_issue(1140, labels=["operator-only"])
    tools, calls = build_tools(
        Fakes(issues=[good, bad], view={1132: good, 1140: bad}, worktree_facts=LIVE)
    )
    assert main(["claim", "1132", "1140", "--worktree", WT], tools) == 3
    assert any(c[:3] == ["issue", "comment", "1132"] for c in calls.gh)
    assert not any(c[:3] == ["issue", "comment", "1140"] for c in calls.gh)


def test_claim_refuses_a_closed_issue():
    issue = make_issue(1132, state="CLOSED")
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=LIVE))
    assert main(["claim", "1132", "--worktree", WT], tools) == 3
    assert not any(c[:2] == ["issue", "comment"] for c in calls.gh)


_CLAIM = ["claim", "1132", "--worktree", WT]


@pytest.mark.parametrize(
    ("argv", "holder", "worktrees"),
    [
        (_CLAIM, None, LIVE),
        (_CLAIM, "worktree-gone", LIVE),
        (["release", "1132", "--worktree", WT], WT, STALE),
        (["reap"], WT, STALE),
    ],
    ids=["claim", "claim-over-a-stale-claim", "release", "reap"],
)
def test_dry_run_prints_the_plan_and_writes_nothing(argv, holder, worktrees, capsys):
    held = [claim_comment(holder, None, "t")] if holder else []
    issue = make_issue(1132, comments=held)
    tools, calls = build_tools(
        Fakes(issues=[issue], view=issue, worktree_facts=worktrees)
    )
    assert main([*argv, "--dry-run"], tools) == 0
    assert "gh issue comment 1132" in capsys.readouterr().out
    assert calls.gh == []


def test_release_posts_the_release_comment():
    issue = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, calls = build_tools(Fakes(issues=[issue], view=issue))
    assert main(["release", "1132", "--worktree", WT], tools) == 0
    assert _released(calls, "1132")


def test_release_refuses_another_worktrees_claim_and_exits_3(capsys):
    issue = make_issue(
        1132,
        comments=[claim_comment("worktree-someone-else", None, "t")],
    )
    tools, calls = build_tools(Fakes(issues=[issue], view=issue))
    assert main(["release", "1132", "--worktree", WT], tools) == 3
    assert "claimed by `worktree-someone-else`" in capsys.readouterr().err
    assert not any(c[:2] == ["issue", "comment"] for c in calls.gh)


def test_claims_json_carries_every_field_of_a_row(capsys):
    held = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, _ = build_tools(Fakes(issues=[held], worktree_facts=STALE))
    assert main(["claims", "--json"], tools) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["number"] for r in rows] == [1132]
    assert rows[0]["worktree"] == WT
    assert rows[0]["live"] is False
    assert "no worktree" in rows[0]["reason"]
    assert rows[0]["age_days"] is None


def test_reap_releases_a_stale_claim_and_leaves_a_live_one():
    # fact: .claude/skills/issue-fanout/SKILL.md#5. Report
    live_wt = "worktree-issue-1140"
    tree = Worktree(
        path="/w/1140", head="abc", branch=live_wt, locked=False, lock_reason=""
    )
    stale = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    live = make_issue(1140, comments=[claim_comment(live_wt, None, "t")])
    tools, calls = build_tools(
        Fakes(issues=[stale, live], worktree_facts=facts([tree], dirty=True))
    )
    assert main(["reap"], tools) == 0
    assert _released(calls, "1132")
    assert not _released(calls, "1140")


def test_claim_loses_a_race_and_reports_who_won(capsys):
    """The rival's claim shows only on the read-back: on the first read `plan_claim` would refuse."""
    rival = "worktree-issue-9999"
    before = make_issue(1132)
    after_rival_won = make_issue(1132, comments=[claim_comment(rival, None, "t")])
    tools, calls = build_tools(
        Fakes(
            issues=[before],
            view={1132: [before, after_rival_won]},
            worktree_facts=LIVE,
        )
    )
    assert main(["claim", "1132", "--worktree", WT], tools) == 3
    assert f"lost the race to `{rival}`" in capsys.readouterr().out
    assert any(c[:3] == ["issue", "comment", "1132"] for c in calls.gh)


def test_reap_refuses_to_release_anything_when_git_fails():
    """A failed git read must not read as "every worktree is gone"."""
    stale = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, calls = build_tools(Fakes(issues=[stale], worktree_facts=facts(ok=False)))
    assert main(["reap"], tools) != 0
    assert not _released(calls, "1132")


def test_claims_warns_but_still_renders_when_git_fails(capsys):
    """An unflagged STALE row invites releasing by hand a claim that is live."""
    held = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, _ = build_tools(Fakes(issues=[held], worktree_facts=facts(ok=False)))
    assert main(["claims"], tools) == 0
    captured = capsys.readouterr()
    assert "1132" in captured.out
    assert "read failed" in captured.err


def test_claim_is_flagged_when_the_worktree_name_matches_no_branch(capsys):
    """Worktree `issue-1132` is on branch `worktree-issue-1132`, and a claim names the branch."""
    issue = make_issue(1132)
    tools, calls = build_tools(
        Fakes(issues=[issue], view=issue, worktree_facts=live_worktree(WT))
    )
    assert main(["claim", "1132", "--worktree", "issue-1132"], tools) == 3
    assert "no worktree" in capsys.readouterr().err
    assert calls.none()


def test_claim_from_an_unlocked_tree_its_session_works_in_needs_no_force():
    # A desktop-app session: its tree is unlocked and, between commits, merged and clean.
    branch = "claude/priceless-wright-db36f0"
    tree = Worktree(
        path="/w/pw", head="abc", branch=branch, locked=False, lock_reason=""
    )
    issue = make_issue(1132)
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            worktree_facts=facts([tree], merged=True),
            held_paths={"/w/pw"},
        )
    )
    assert main(["claim", "1132", "--worktree", branch], tools) == 0
    assert any(f"Claim: `{branch}`" in a for c in calls.gh for a in c)


def test_reap_keeps_a_claim_on_an_unlocked_tree_a_live_process_works_in():
    tree = Worktree(path="/w/wt", head="abc", branch=WT, locked=False, lock_reason="")
    issue = make_issue(1132, comments=[claim_comment(WT, None, "t")])
    tools, calls = build_tools(
        Fakes(
            issues=[issue],
            worktree_facts=facts([tree], merged=True),
            held_paths={"/w/wt"},
        )
    )
    assert main(["reap"], tools) == 0
    assert not _released(calls, "1132")


def test_claim_force_overrides_the_stale_at_birth_refusal():
    """A resumed orchestrator re-claims without its lock."""
    issue = make_issue(1132)
    tools, calls = build_tools(Fakes(issues=[issue], view=issue, worktree_facts=STALE))
    assert main(["claim", "1132", "--worktree", WT, "--force"], tools) == 0
    assert any(f"Claim: `{WT}`" in a for c in calls.gh for a in c)


def test_close_keeps_the_issue_in_its_session_milestone():
    issue = make_issue(
        1132,
        comments=[claim_comment(WT, None, "t")],
    )
    issue["milestone"] = {"title": "Focus", "description": description_for(WT)}
    tools, calls = build_tools(Fakes(issues=[issue], view=issue))
    assert main(["close", "1132", "--fixed"], tools) == 0
    assert _released(calls, "1132")
    assert not any("--remove-milestone" in c for c in calls.gh)


def test_claim_refuses_a_worktree_name_the_trailer_cannot_carry(capsys):
    """Its claim would post, then fail its own read-back as a race lost to nobody."""
    issue = make_issue(1132)
    tools, calls = build_tools(Fakes(issues=[issue], view=issue))
    with pytest.raises(SystemExit) as exc:
        main(["claim", "1132", "--worktree", "worktree-`bad"], tools)
    assert exc.value.code == 64
    assert calls.none()
    err = capsys.readouterr().err
    assert "argument --worktree" in err and "backtick" in err


def test_a_read_back_that_finds_no_claim_does_not_report_a_race(capsys):
    """An unparseable trailer or a comment past gh's page cap reads back empty; no rival exists."""
    before = make_issue(1132)
    tools, _ = build_tools(
        Fakes(
            issues=[before],
            view={1132: [before, make_issue(1132)]},
            worktree_facts=LIVE,
        )
    )
    assert main(["claim", "1132", "--worktree", WT], tools) == 3
    out = capsys.readouterr().out
    assert "read-back found no claim" in out
    assert "lost the race" not in out


def test_release_all_releases_only_the_claims_that_worktree_holds(capsys):
    mine = [
        make_issue(n, comments=[claim_comment(WT, None, "t")]) for n in (1132, 1133)
    ]
    other = make_issue(1134, comments=[claim_comment("worktree-other", None, "t")])
    tools, calls = build_tools(Fakes(issues=[*mine, other]))
    assert main(["release", "--all", "--worktree", WT], tools) == 0
    assert [n for n in ("1132", "1133", "1134") if _released(calls, n)] == [
        "1132",
        "1133",
    ]
