"""Which milestone a claim files its issue under, and which milestone refuses the claim."""

import pytest
from _findings_fakes import Fakes, build_tools, live_worktree, make_issue

from dev.findings import main
from dev.findings_lib.milestone import description_for

WT = "worktree-issue-1132"
LIVE = live_worktree(WT)

LEAD = "worktree-backup-lead"
MILESTONES = "repos/DanielH2018/server/milestones"


def _project(branch=LEAD, state="open"):
    return {
        "title": "Backups",
        "number": 9,
        "state": state,
        "description": description_for(branch, project=True),
    }


def _claim_from(held_in, capsys):
    """`claim 1132 --worktree WT` on an issue the milestone ``held_in`` holds."""
    issue = {**make_issue(1132), "milestone": held_in}
    tools, _ = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            worktree_facts=LIVE,
            api={MILESTONES: [[held_in]]},
        )
    )
    code = main(["claim", "1132", "--worktree", WT, "--dry-run"], tools)
    return code, capsys.readouterr()


def test_claim_refuses_an_issue_another_branch_open_project_reserves(capsys):
    code, captured = _claim_from(_project(), capsys)
    assert code == 3
    assert captured.out == ""
    assert f"#1132 refused: reserved by project `Backups` of `{LEAD}`" in captured.err
    assert f"`milestone remove 1132 --worktree {LEAD}` takes it out" in captured.err


@pytest.mark.parametrize(
    "held_in",
    [
        _project(branch=WT),
        _project(state="closed"),
        {**_project(), "description": description_for(LEAD)},
    ],
    ids=[
        "the-branch-its-batches-claim-under",
        "a-closed-project",
        "a-session-milestone",
    ],
)
def test_claim_takes_an_issue_no_project_reserves_against_the_branch(held_in, capsys):
    code, captured = _claim_from(held_in, capsys)
    assert code == 0
    assert f"#1132 would be claimed by `{WT}`" in captured.out


def _dotfiles_launch_claim(launched_by, capsys):
    """`place launch`'s claim of dotfiles #1513 for its batch, launched by ``launched_by``."""
    issue = {**make_issue(1513), "milestone": _project()}
    batch = "worktree-fanout-1513"
    tools, _ = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            worktree_facts=live_worktree(batch),
            milestone_titles={batch: "Batch milestone"},
            api={"repos/DanielH2018/dotfiles/milestones": [[_project()]]},
        )
    )
    argv = ["claim", "1513", "--worktree", batch, "--repo", "DanielH2018/dotfiles"]
    code = main([*argv, "--launched-by", launched_by, "--dry-run"], tools)
    return code, capsys.readouterr()


def test_a_batch_its_project_branch_launched_claims_and_leaves_the_issue_in_the_project(
    capsys,
):
    code, captured = _dotfiles_launch_claim(LEAD, capsys)
    assert code == 0
    assert "#1513 would be claimed by `worktree-fanout-1513`" in captured.out
    assert "--milestone" not in captured.out


def test_a_batch_another_branch_launched_is_refused_by_the_project(capsys):
    code, captured = _dotfiles_launch_claim("claude/someone-else", capsys)
    assert code == 3
    assert captured.out == ""
    assert f"#1513 refused: reserved by project `Backups` of `{LEAD}`" in captured.err


@pytest.mark.parametrize(("state", "moved"), [("open", False), ("closed", True)])
def test_claim_moves_an_issue_out_of_an_operator_milestone_only_once_it_closed(
    state, moved, capsys
):
    operator = {"title": "Operator", "number": 3, "state": state, "description": ""}
    issue = {**make_issue(1132), "milestone": operator}
    tools, _ = build_tools(
        Fakes(
            issues=[issue],
            view=issue,
            worktree_facts=LIVE,
            milestone_titles={WT: "Opt-in milestones"},
            api={MILESTONES: [[operator]]},
        )
    )
    assert main(["claim", "1132", "--worktree", WT, "--dry-run"], tools) == 0
    assert ("--milestone Opt-in milestones" in capsys.readouterr().out) == moved
