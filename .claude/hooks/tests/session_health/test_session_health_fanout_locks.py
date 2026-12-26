#!/usr/bin/env python3
"""Tests for how the other-live-sessions scan judges a fan-out worktree lock.

A `fanout-<batch>` lock carries no pid, so its batch unit's systemd state decides whether the
tree is live. The fake `systemctl` on `PATH` stands in for the user manager: it reports
`active` for one unit and `inactive` for every other, which is what a collected transient
unit reads.

Run: uv run pytest .claude/hooks/tests/session_health/test_session_health_fanout_locks.py
"""

import os
import types
from datetime import UTC, datetime

from _session_health import hook as _mod
from lib.proc_testing import fake_bin, live_session_lock, path_with


_ACTIVE_UNIT = "fanout-200"
_SYSTEMCTL = f"""#!/bin/sh
case "$*" in
  *{_ACTIVE_UNIT}.service*) echo active ;;
  *) echo inactive ;;
esac
"""
# `other_live_sessions` takes no `now=`, so the lock is dated far back to stay past `GRACE_S`.
_LOCKED_AT = datetime(2026, 1, 1, tzinfo=UTC).timestamp()


def _locked_tree(root, name, reason):
    """A worktree directory whose lock file `git worktree lock` wrote two days ago."""
    tree = root / name
    gitdir = root / "gitdirs" / name
    tree.mkdir()
    gitdir.mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {gitdir}\n")
    lock = gitdir / "locked"
    lock.write_text(reason)
    os.utime(lock, (_LOCKED_AT, _LOCKED_AT))
    return f"worktree {tree}\nHEAD bbb\nbranch refs/heads/{name}\nlocked {reason}\n\n"


def test_the_scan_leaves_out_a_finished_batch_and_a_project_no_process_holds(
    tmp_path, monkeypatch
):
    stubs = fake_bin(tmp_path / "bin", systemctl=_SYSTEMCTL)
    monkeypatch.setenv("PATH", path_with(stubs))
    porcelain = "worktree /repo\nHEAD aaa\nbranch refs/heads/master\n\n" + "".join(
        _locked_tree(tmp_path, name, reason)
        for name, reason in (
            ("finished-batch", "fanout-100"),
            ("running-batch", _ACTIVE_UNIT),
            ("claude-session", live_session_lock()),
            ("dead-project", "coordinator: project Backups"),
        )
    )

    def run(cmd, *_a, **_k):
        out = porcelain if cmd[:2] == ["git", "worktree"] else ""
        return types.SimpleNamespace(stdout=out, stderr="", returncode=0)

    def scan(show_all):
        return _mod.other_live_sessions(
            "/repo", run=run, git_dirty=lambda *a, **k: False, show_all=show_all
        )

    assert sorted(scan(show_all=True)) == [
        "  • claude-session — no commits yet",
        "  • running-batch — no commits yet",
    ]
    [count] = scan(show_all=False)
    assert count.startswith("  2 other live sessions")


def test_sessions_names_each_project_no_live_session_holds():
    from dev.fanout_lib.coordinators import Project

    found = [
        Project("Backups", "claude/backups", "/w/backups", live=False),
        Project("Docs", "claude/docs", "/w/docs", live=True),
    ]

    lines = _mod.dead_project_lines(projects=lambda: found)

    assert lines[0] == (
        '  ✗ project "Backups" has no live session: claude/backups at /w/backups; '
        "no batch waits on it"
    )
    assert not any("Docs" in line for line in lines)
    assert _mod.dead_project_lines(projects=lambda: found[1:]) == []
