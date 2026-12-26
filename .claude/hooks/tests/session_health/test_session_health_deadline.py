"""The SessionStart banner runs its probes at once, under one total deadline."""

import json
import subprocess
import sys
import threading
import types

from _hook_testing import HOOKS
from _session_health import hook as _mod
from _session_health import quiet_probes
from lib.proc_testing import live_session_lock


def test_the_probes_run_at_the_same_time(capsys):
    # Each probe waits for the other: run in turn, the first never returns and the barrier times
    # out.
    barrier = threading.Barrier(2, timeout=5)

    def target_problems():
        barrier.wait()
        return ["  ✗ target loki [loki:3100] down"]

    def stale_worktree_lines(repo):
        barrier.wait()
        return ["  old-thing — worktree-old-thing merged"]

    probes = quiet_probes(
        target_problems=target_problems, stale_worktree_lines=stale_worktree_lines
    )
    assert _mod.main(**probes) == 0
    out = capsys.readouterr().out
    assert "loki" in out
    assert "old-thing" in out


def test_a_probe_past_the_deadline_is_named_and_the_rest_still_print(capsys):
    never = threading.Event()

    def hung(repo):
        never.wait()
        return ["  never printed"]

    probes = quiet_probes(
        target_problems=lambda: ["  ✗ target loki [loki:3100] down"],
        stale_worktree_lines=hung,
    )
    try:
        assert _mod.main(deadline=0.2, **probes) == 0
    finally:
        never.set()
    out = capsys.readouterr().out
    assert "loki" in out
    assert "the removable-worktree survey did not finish within 0.2s" in out
    assert "never printed" not in out


def test_a_probe_whose_subprocess_timed_out_is_named(capsys):
    def stale_worktree_lines(repo):
        raise subprocess.TimeoutExpired("prune-worktrees.py", 5)

    assert _mod.main(**quiet_probes(stale_worktree_lines=stale_worktree_lines)) == 0
    operator = json.loads(capsys.readouterr().out)["systemMessage"]
    assert "the removable-worktree survey timed out after 5s, skipped" in operator


def test_a_hung_worktree_costs_its_own_session_line_only():
    porcelain = (
        "worktree /repo\nHEAD aaa\nbranch refs/heads/master\n\n"
        "worktree /repo/.claude/worktrees/slow\nHEAD bbb\nbranch refs/heads/slow\n"
        f"locked {live_session_lock()}\n\n"
        "worktree /repo/.claude/worktrees/fast\nHEAD ccc\nbranch refs/heads/fast\n"
        f"locked {live_session_lock()}\n\n"
    )
    never = threading.Event()

    def run(cmd, *_a, **_k):
        if cmd[:2] == ["git", "worktree"]:
            out = porcelain
        elif "/repo/.claude/worktrees/slow" in cmd:
            never.wait()
            out = ""
        elif "status" in cmd:
            out = ""
        else:
            out = "file.py\n"
        return types.SimpleNamespace(stdout=out, stderr="", returncode=0)

    try:
        lines = _mod.other_live_sessions(
            "/repo", run=run, git_dirty=lambda *a, **k: False, deadline=0.2
        )
    finally:
        never.set()
    assert lines == [
        "  ⚠ the scan of slow did not finish within 0.2s, skipped",
        "  • fast — file.py",
    ]


def test_the_total_deadline_fits_inside_the_hook_budget():
    settings = json.loads(HOOKS.with_name("settings.json").read_text(encoding="utf-8"))
    budgets = [
        hook["timeout"]
        for group in settings["hooks"]["SessionStart"]
        for hook in group["hooks"]
        if hook["command"].endswith("run-hook.sh session-health")
    ]
    assert budgets, "settings.json registers no session-health SessionStart hook"
    # The rest of the budget pays for `uv run` starting the interpreter and for printing.
    assert _mod.TOTAL_DEADLINE_S <= min(budgets) - 4
    # The session scan names a slow tree before the outer deadline drops the whole list.
    assert (
        _mod.LOCK_CHECK_DEADLINE_S + _mod.SESSION_SCAN_DEADLINE_S
        < _mod.TOTAL_DEADLINE_S
    )


_HUNG_LOCK_CHECK = """
import sys, time
sys.path.insert(0, sys.argv[1])
from hooklib.sections import keep_where
print(keep_where(["hung", "dead"], lambda t: time.sleep(60) if t == "hung" else False, 0.2))
"""


def test_a_hung_lock_check_keeps_its_tree_and_never_holds_the_exit():
    # A worker the interpreter joins at exit would hold this process for the full 60s.
    proc = subprocess.run(
        [sys.executable, "-c", _HUNG_LOCK_CHECK, str(HOOKS)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    assert proc.stdout.strip() == "['hung']"
