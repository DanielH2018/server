"""The block-footguns tmpfs-worktree rule: `git worktree add` onto a tmpfs.

The rule's own cases read a fixture mount table, so they hold on a host whose `/tmp` is on
disk. The cases through `decide` read the host's table and aim at `/dev/shm`, which is a tmpfs
on every Linux host and CI runner.

Run: uv run pytest .claude/hooks
"""

import importlib.util
import os
import shlex
import sys
from pathlib import Path

import pytest

_HOOK = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "block-footguns.py",
)
sys.path.insert(0, os.path.dirname(_HOOK))
_spec = importlib.util.spec_from_file_location("block_footguns", _HOOK)
assert _spec and _spec.loader, "spec_from_file_location found no loader"
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
import _tmpfs_worktree_rule as _rule  # noqa: E402  (needs the hooks directory on sys.path)

_MOUNTS = """\
/dev/mapper/vg-root / ext4 rw,relatime 0 0
tmpfs /run tmpfs rw,nosuid,nodev 0 0
tmpfs /tmp tmpfs rw,nosuid,nodev,usrquota 0 0
/dev/sdb1 /tmp/disk ext4 rw 0 0
"""
_REPO = Path("/home/ubuntu/server")
_SCRATCH = "/tmp/user/1000/claude-1000/session/scratchpad"


@pytest.fixture
def mounts(tmp_path, monkeypatch):
    table = tmp_path / "mounts"
    table.write_text(_MOUNTS)
    monkeypatch.delenv("UNSET_DIR", raising=False)
    monkeypatch.setenv("TMPDIR", "/tmp/user/1000")
    monkeypatch.setenv("HOME", "/home/ubuntu")
    return table


def _judge(
    command: str, table: Path, here: Path = _REPO, **assigned: str
) -> str | None:
    return _rule.tmpfs_worktree_problem(shlex.split(command), here, assigned, table)


@pytest.mark.parametrize(
    ("command", "assigned"),
    [
        (f"git worktree add -q --detach {_SCRATCH}/wt-mut0 origin/master", {}),
        ("git worktree add -q --detach $S/wt-mut$i e6bae95f1", {"S": _SCRATCH}),
        ("git worktree add -b x ${S}/wt origin/master", {"S": _SCRATCH}),
        ("git worktree add $TMPDIR/wt origin/master", {}),
        (f"git -C {_REPO} worktree add -b claude/x /tmp/wt origin/master", {}),
        ("git -C /tmp/a worktree add ../wt", {}),
        ("git worktree add --lock --reason why -- /tmp/wt", {}),
    ],
)
def test_a_worktree_on_a_tmpfs_is_flagged(mounts, command, assigned):
    reason = _judge(command, mounts, **assigned)
    assert reason and "on the /tmp tmpfs" in reason


def test_a_relative_worktree_from_a_tmpfs_directory_is_flagged(mounts):
    assert _judge("git worktree add wt", mounts, here=Path("/tmp/user/1000"))


@pytest.mark.parametrize(
    "command",
    [
        "git worktree add .claude/worktrees/x origin/master",
        "git worktree add /var/tmp/wt origin/master",
        "git worktree add ~/wt origin/master",
        "git worktree add /tmp/disk/wt origin/master",
        "git worktree add --lock --reason /tmp/note /var/tmp/wt",
        "git worktree add $UNSET_DIR/wt origin/master",
        f"git worktree remove {_SCRATCH}/wt-mut0",
        "git worktree list",
        f"ls {_SCRATCH}/wt-mut0",
    ],
)
def test_a_worktree_off_a_tmpfs_is_clean(mounts, command):
    assert _judge(command, mounts) is None


def test_an_unreadable_mount_table_is_clean(tmp_path):
    assert _judge("git worktree add /tmp/wt", tmp_path / "missing") is None


@pytest.mark.parametrize(
    "command",
    [
        "S=/dev/shm/scratch; for i in 0 1 2; do git worktree add -q --detach $S/wt$i HEAD; done",
        'export S=/dev/shm/scratch && git worktree add "$S/wt" HEAD',
        "cd /dev/shm && git worktree add wt HEAD",
        "git fetch -q origin && git worktree add -q -b claude/x /dev/shm/wt origin/master",
    ],
)
def test_the_hook_flags_a_worktree_on_the_hosts_tmpfs(command):
    verdict, reason = _mod.decide(command, cwd=str(_REPO))
    assert verdict == "deny"
    assert "on the /dev/shm tmpfs" in reason


def test_the_hook_leaves_a_worktree_under_the_repo_alone():
    command = "S=.claude/worktrees; git worktree add $S/x HEAD"
    assert _mod.decide(command, cwd=str(_REPO)) == (None, None)
