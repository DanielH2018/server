"""`block-batch-push` keeps a fan-out batch's push and PR on the batch's own branch.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_batch_push.py
"""

import importlib.util
import os
import subprocess
import sys

import pytest
from _hook_common import parse_payload

_HOOKS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _HOOKS)  # the arm imports _hook_common

_spec = importlib.util.spec_from_file_location(
    "block_batch_push", os.path.join(_HOOKS, "block-batch-push.py")
)
assert _spec and _spec.loader
arm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(arm)

OWN = "worktree-fanout-11914"
ORCHESTRATOR = "claude/readonly-rootfs-2b18e8"


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, timeout=30
    )


@pytest.fixture
def batch(tmp_path, monkeypatch):
    """A batch worktree on its own branch, with no upstream, as `launch` cuts it."""
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "CLAUDE_WORKTREE_PREFIX",
    ):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / ".claude" / "worktrees" / "fanout-11914"
    (root / ".fanout").mkdir(parents=True)
    (root / ".fanout" / "brief.md").write_text("brief\n")
    _git(root, "init", "-q", "-b", OWN)
    return root


def _decide(command, cwd):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    return arm.decision(parse_payload(payload).bash())


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin HEAD",
        f"git push -u origin {OWN}",
        f"git push origin HEAD:{OWN}",
        f"git push origin +HEAD:refs/heads/{OWN}",
        "git push --force-with-lease",
        f"git push --recurse-submodules check origin {OWN}",
        f"git push -u origin {OWN} 2>&1 | tail -3",
        f"git push -u origin {OWN} > push.log 2>/dev/null",
        f"git push -n origin HEAD:{ORCHESTRATOR}",
        f"gh pr create --draft --head {OWN} --title t --body-file b.md",
        f"gh pr create -H DanielH2018:{OWN} --title -Hx",
        "gh pr create --draft --title t",
        "git status && git log -1",
    ],
)
def test_a_push_or_pr_on_the_batchs_own_branch_is_clean(batch, command):
    assert _decide(command, batch) is None


@pytest.mark.parametrize(
    ("command", "destination"),
    [
        (f"git push origin HEAD:{ORCHESTRATOR}", ORCHESTRATOR),
        (f"git push -u origin {ORCHESTRATOR}", ORCHESTRATOR),
        (f"git push origin > push.log {ORCHESTRATOR}", ORCHESTRATOR),
        (f"git push -o '>' origin HEAD:{ORCHESTRATOR}", ORCHESTRATOR),
        (
            f"git add -A && git commit -m x && git push --set-upstream origin HEAD:{ORCHESTRATOR}",
            ORCHESTRATOR,
        ),
        (f"git -C /elsewhere push origin HEAD:refs/heads/{ORCHESTRATOR}", ORCHESTRATOR),
        (f"git push origin --delete {ORCHESTRATOR}", ORCHESTRATOR),
        ("git push origin :master", "master"),
        ("git push --all origin", "*"),
        ("git push origin HEAD:worktree-fanout-12004", "worktree-fanout-12004"),
        (
            "git push origin HEAD:worktree-claude+fanout-11914",
            "worktree-claude+fanout-11914",
        ),
        (f"gh pr create --draft --head {ORCHESTRATOR} --title t", ORCHESTRATOR),
        (f"gh pr create -H DanielH2018:{ORCHESTRATOR}", ORCHESTRATOR),
        (f"GH_TOKEN=x timeout 60 gh pr create --head {ORCHESTRATOR}", ORCHESTRATOR),
        (f"gh pr new --head {ORCHESTRATOR}", ORCHESTRATOR),
    ],
)
def test_a_push_or_pr_naming_another_branch_is_flagged(batch, command, destination):
    verdict = _decide(command, batch)
    assert verdict is not None and verdict[0] == "deny"
    assert f"targets `{destination}`" in verdict[1]


@pytest.mark.parametrize(
    "command", ["git push", "git push origin", "gh pr create --draft"]
)
def test_an_implicit_destination_upstream_of_another_branch_is_flagged(batch, command):
    """Batch 11914's shape: its branch's upstream named the orchestrator's branch."""
    _git(batch, "config", f"branch.{OWN}.remote", "origin")
    _git(batch, "config", f"branch.{OWN}.merge", f"refs/heads/{ORCHESTRATOR}")
    verdict = _decide(command, batch)
    assert verdict is not None and ORCHESTRATOR in verdict[1]


def test_a_bare_push_from_another_checked_out_branch_is_flagged(batch):
    _git(batch, "checkout", "-q", "-b", "side")
    verdict = _decide("git push -u origin HEAD", batch)
    assert verdict is not None and "`side`" in verdict[1]


@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin worktree-fanout-11914",
        "gh pr create --draft --head worktree-fanout-11914",
    ],
)
def test_naming_the_batchs_branch_from_another_branch_names_the_rename(batch, command):
    _git(batch, "checkout", "-q", "-b", "claude/fanout-11914")
    verdict = _decide(command, batch)
    assert verdict is not None
    assert "`git branch -m claude/fanout-11914 worktree-fanout-11914`" in verdict[1]


def test_the_agent_users_rename_carries_its_prefix(batch, monkeypatch):
    monkeypatch.setenv("CLAUDE_WORKTREE_PREFIX", "claude")
    _git(batch, "checkout", "-q", "-b", "claude/fanout-11914")
    verdict = _decide("git push -u origin HEAD", batch)
    assert verdict is not None
    assert (
        "`git branch -m claude/fanout-11914 worktree-claude+fanout-11914`" in verdict[1]
    )


@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin HEAD",
        "gh pr create --head claude/fanout-actions-issues-794399",
    ],
)
def test_a_fanout_named_desktop_session_without_a_brief_is_not_a_batch(
    tmp_path, monkeypatch, command
):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    session = tmp_path / ".claude" / "worktrees" / "fanout-actions-issues-794399"
    session.mkdir(parents=True)
    _git(session, "init", "-q", "-b", "claude/fanout-actions-issues-794399")
    assert _decide(command, session) is None


def test_a_batch_that_deleted_its_brief_is_still_fenced_while_launch_holds_its_lock(
    batch, tmp_path
):
    admin = tmp_path / ".git" / "worktrees" / "fanout-11914"
    admin.mkdir(parents=True)
    (admin / "locked").write_text("fanout-11914\n")
    (batch / ".fanout" / "brief.md").unlink()
    assert _decide(f"git push origin HEAD:{ORCHESTRATOR}", batch) is not None
    (admin / "locked").write_text("coordinator: project Backlog fan-out\n")
    assert _decide(f"git push origin HEAD:{ORCHESTRATOR}", batch) is None


def test_outside_a_batch_any_destination_is_clean(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    session = tmp_path / ".claude" / "worktrees" / "fanout-ssh-connection-reuse"
    session.mkdir(parents=True)
    assert _decide(f"git push origin HEAD:{ORCHESTRATOR}", session) is None
