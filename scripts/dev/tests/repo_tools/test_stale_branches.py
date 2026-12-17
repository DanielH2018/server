"""`stale_branches.py`: which branches on origin the report names, and its fail-closed exit.

Run: uv run pytest scripts/dev/tests/repo_tools/test_stale_branches.py
"""

from dev.fanout_lib.target import batch_issues
from dev.stale_branches import IDLE_DAYS, Branch, Stale, main, stale

DAY = 86400
NOW = 100 * DAY
OLD = NOW - IDLE_DAYS * DAY


def test_an_idle_unheld_branch_is_reported_with_its_batch_issues():
    found = stale(
        [Branch("worktree-fanout-11187-12043", OLD - DAY)], "master", set(), NOW
    )

    assert found == [
        Stale("worktree-fanout-11187-12043", IDLE_DAYS + 1, (11187, 12043))
    ]


def test_a_held_young_renovate_or_default_branch_is_not_reported():
    branches = [
        Branch("worktree-fanout-1", OLD),
        Branch("claude/young", OLD + 1),
        Branch("renovate/foo", OLD),
        Branch("master", OLD),
    ]

    assert stale(branches, "master", {"worktree-fanout-1"}, NOW) == []


def test_batch_issues_reads_every_shape_a_batch_name_takes():
    assert batch_issues("fanout-12183") == (12183,)
    assert batch_issues("worktree-fanout-11187-12043") == (11187, 12043)
    assert batch_issues("worktree-agent+fanout-7") == (7,)
    assert batch_issues("claude/landing-queue-model") == ()


def test_the_report_names_the_stale_branch_and_its_issue(capsys):
    code = main(
        [],
        registers=[("the open PRs", lambda repo: {"worktree-fanout-2"})],
        read_branches=lambda repo: (
            [Branch("worktree-fanout-1", OLD), Branch("worktree-fanout-2", OLD)],
            "master",
        ),
        now=lambda: NOW,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "worktree-fanout-1  idle 7d  #1" in out
    assert "worktree-fanout-2" not in out


def test_an_unread_register_fails_the_report_and_names_no_branch(capsys):
    code = main(
        [],
        registers=[("the claims", lambda repo: None)],
        read_branches=lambda repo: ([Branch("worktree-fanout-1", OLD)], "master"),
        now=lambda: NOW,
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "the claims could not be read" in captured.err
    assert "worktree-fanout-1" not in captured.out
