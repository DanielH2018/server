"""`block-batch-push` keeps a fan-out batch's push and PR on the batch's own branch.

Run: uv run pytest .claude/hooks/tests/bash_guards/test_block_batch_push.py
"""

import io
import json
import subprocess
import sys

import pytest
from _hook_testing import bash_call, batch_worktree, load_hook

arm = load_hook("block-batch-push")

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
    root = batch_worktree(tmp_path, "fanout-11914")
    _git(root, "init", "-q", "-b", OWN)
    return root


def _decide(command, cwd):
    return arm.decision(bash_call(command, cwd))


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


def test_outside_a_batch_any_destination_is_clean(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    session = tmp_path / ".claude" / "worktrees" / "fanout-ssh-connection-reuse"
    session.mkdir(parents=True)
    assert _decide(f"git push origin HEAD:{ORCHESTRATOR}", session) is None


def test_the_hook_another_repos_batch_runs_denies_a_push_to_another_branch(
    batch, monkeypatch, capsys
):
    """`fanout_lib.hook_settings` registers this arm alone, so its `main` answers there."""
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "git push origin :master"},
        "cwd": str(batch),
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert arm.main() == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
