"""`stale_branches.py`: which branches on origin the report names, and its exit codes.

The Dependency Dashboard is Renovate's own record of the `renovate/*` branches it holds back.

Run: uv run pytest scripts/dev/tests/repo_tools/test_stale_branches.py
"""

from dev.held_branches import Claim
from dev.stale_branches import (
    DASHBOARD_TITLE,
    IDLE_DAYS,
    Branch,
    dashboard_branches,
    main,
    remote_branches,
)
from lib.exit_codes import FAILED, OK, TEMP_FAIL
from lib.git_testing import git, init_repo, scrub_process_git_env

DAY = 86400
NOW = 100 * DAY
OLD = NOW - IDLE_DAYS * DAY


def _dashboard(body: str) -> list[dict]:
    return [
        {"title": DASHBOARD_TITLE, "body": body, "author": {"login": "app/renovate"}}
    ]


def test_the_dashboard_names_a_branch_under_any_verb_and_with_a_parenthesised_slug():
    # A `)` stop captured the slug without its closing paren.
    manual = "renovate/k8s-image-redis-(manual-k8s_autodeploy-false)"
    body = (
        " - [ ] <!-- approve-branch=renovate/c -->x\n"
        " - [ ] <!-- other-verb-branch=renovate/d -->y\n"
        f" - [ ] <!-- unpend-branch={manual}-->Pin redis\n"
    )
    assert dashboard_branches(_dashboard(body)) == {"renovate/c", "renovate/d", manual}
    assert dashboard_branches([]) is None


def _renovate_report(dashboard: set[str] | None) -> int:
    return main(
        ["--names"],
        read_prs=lambda repo: {"renovate/open"},
        read_claims=lambda repo: [],
        read_branches=lambda repo: (
            [
                Branch(name, OLD)
                for name in (
                    "renovate/held",
                    "renovate/left",
                    "renovate/open",
                    "worktree-x",
                )
            ],
            "master",
        ),
        read_dashboard=lambda repo: dashboard,
        now=lambda: NOW,
    )


def test_a_renovate_branch_is_reported_only_when_no_pr_and_no_dashboard_entry_holds_it(
    capsys,
):
    assert _renovate_report({"renovate/held"}) == FAILED
    assert capsys.readouterr().out == "renovate/left\nworktree-x\n"


def test_an_unread_dashboard_names_no_renovate_branch_and_fails(capsys):
    assert _renovate_report(None) == TEMP_FAIL
    captured = capsys.readouterr()
    assert captured.out == "worktree-x\n"
    assert "Dependency Dashboard could not be read" in captured.err


def test_the_report_names_the_stale_branch_and_its_issue(capsys):
    code = main(
        [],
        read_prs=lambda repo: {"worktree-fanout-2"},
        read_claims=lambda repo: [],
        read_dashboard=lambda repo: set(),
        read_branches=lambda repo: (
            [Branch("worktree-fanout-1", OLD), Branch("worktree-fanout-2", OLD)],
            "master",
        ),
        now=lambda: NOW,
    )

    out = capsys.readouterr().out
    assert code == FAILED
    assert "worktree-fanout-1  idle 7d  #1" in out
    assert "worktree-fanout-2" not in out


def test_an_unread_register_judges_nothing_and_names_no_branch(capsys):
    code = main(
        [],
        read_prs=lambda repo: set(),
        read_claims=lambda repo: None,
        read_branches=lambda repo: ([Branch("worktree-fanout-1", OLD)], "master"),
        now=lambda: NOW,
    )

    captured = capsys.readouterr()
    assert code == TEMP_FAIL
    assert "the claims could not be read" in captured.err
    assert "worktree-fanout-1" not in captured.out


def test_a_batch_branch_whose_issue_another_branch_claims_is_not_reported(capsys):
    code = main(
        [],
        read_prs=lambda repo: set(),
        read_claims=lambda repo: [Claim(12183, "worktree-issue-fanout-2026-12-16")],
        read_dashboard=lambda repo: set(),
        read_branches=lambda repo: ([Branch("worktree-fanout-12183", OLD)], "master"),
        now=lambda: NOW,
    )

    assert code == OK
    assert "worktree-fanout-12183" not in capsys.readouterr().out


def test_names_prints_only_each_stale_branch_name(capsys):
    code = main(
        ["--names"],
        read_prs=lambda repo: set(),
        read_claims=lambda repo: [],
        read_dashboard=lambda repo: set(),
        read_branches=lambda repo: (
            [Branch("worktree-fanout-1", OLD), Branch("worktree-fanout-2", NOW)],
            "master",
        ),
        now=lambda: NOW,
    )

    assert code == FAILED
    assert capsys.readouterr().out == "worktree-fanout-1\n"


def test_a_clone_with_no_origin_head_still_learns_the_default_branch(
    tmp_path, monkeypatch
):
    scrub_process_git_env(monkeypatch)
    origin = init_repo(tmp_path / "origin", initial_commit="i")
    git(origin, "branch", "worktree-fanout-5")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "remote", "set-head", "origin", "--delete")

    branches, default = remote_branches(str(clone))

    assert default == "master"
    assert {b.name for b in branches} == {"master", "worktree-fanout-5"}
