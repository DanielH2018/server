#!/usr/bin/env python3
"""Tests for the SessionStart hook's other-live-sessions lines.

Run: uv run pytest .claude/hooks
"""

import subprocess
import types

from _session_health import hook as _mod
from lib.proc_testing import live_session_lock


def _result(stdout, returncode=0):
    return types.SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


def _porcelain(*names):
    return "worktree /repo\nHEAD aaa\nbranch refs/heads/master\n\n" + "".join(
        f"worktree /repo/.claude/worktrees/{name}\nHEAD bbb\nbranch refs/heads/{name}\n"
        f"locked {live_session_lock()}\n\n"
        for name in names
    )


def test_a_tree_git_refuses_to_judge_is_still_listed():
    # git refuses a `status` in a tree another user owns.
    def refused(*a, **k):
        raise subprocess.CalledProcessError(128, ["git", "status"])

    def run(cmd, *_a, **_k):
        return _result(_porcelain("theirs") if cmd[:2] == ["git", "worktree"] else "")

    lines = _mod.other_live_sessions("/repo", run=run, git_dirty=refused, show_all=True)
    assert lines == ["  • theirs — no commits yet"]


def test_only_a_session_sharing_a_path_gets_its_own_line():
    porcelain = _porcelain("near", "far", "empty")
    diffs = {
        "/repo": "shared.py\nmine.py\n",
        "/repo/.claude/worktrees/near": "shared.py\ntheirs.py\n",
        "/repo/.claude/worktrees/far": "elsewhere.py\n",
        "/repo/.claude/worktrees/empty": "",
    }

    def run(cmd, *_a, **_k):
        if cmd[:2] == ["git", "worktree"]:
            return _result(porcelain)
        if "status" in cmd:
            return _result("?? scratch.py\n" if cmd[2] == "/repo" else "")
        return _result(diffs[cmd[2]])

    lines = _mod.other_live_sessions("/repo", run=run, git_dirty=lambda *a, **k: False)
    assert lines == [
        "  • near — shared.py",
        "  2 other live sessions, no overlap with this branch — "
        f"`{_mod.SESSIONS_COMMAND}` lists them",
    ]


def test_uncommitted_edits_on_both_sides_count_as_overlap():
    porcelain = _porcelain("near", "far")
    statuses = {
        "/repo": " M CLAUDE.md\n",
        "/repo/.claude/worktrees/near": " M CLAUDE.md\n",
        "/repo/.claude/worktrees/far": "?? other.md\n",
    }

    def run(cmd, *_a, **_k):
        if cmd[:2] == ["git", "worktree"]:
            return _result(porcelain)
        return _result(statuses[cmd[2]] if "status" in cmd else "")

    lines = _mod.other_live_sessions("/repo", run=run, git_dirty=lambda *a, **k: True)
    assert lines == [
        "  • near — CLAUDE.md (+ uncommitted)",
        "  1 other live session, no overlap with this branch — "
        f"`{_mod.SESSIONS_COMMAND}` lists them",
    ]
