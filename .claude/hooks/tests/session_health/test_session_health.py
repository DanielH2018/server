#!/usr/bin/env python3
"""Tests for the SessionStart health-banner hook.

The hook must: stay silent when all-green, surface down scrape targets when they exist, and
degrade a failed probe to a skip. A bug outside the probes exits non-zero, which
`run-hook.sh` reports. We exercise the pure helpers directly and stub `_run` so the suite needs no live
Prometheus.

Run: uv run pytest .claude/hooks
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

from _session_health import HOOK
from _session_health import hook as _mod
from _session_health import quiet_probes
from lib.proc_testing import fake_bin, path_with, write_exec


def test_a_crash_in_main_exits_non_zero_so_run_hook_can_report_it(tmp_path):
    """`run-hook.sh` reports a crash only on a non-zero exit, so main's raise must escape.

    The copy sits beside a stub `_hook_common` whose `read_payload` raises, the first call
    `main` makes, so nothing on the host is read.
    """
    copy = tmp_path / "session-health.py"
    shutil.copy(HOOK, copy)
    (tmp_path / "_hook_common.py").write_text(
        "def primary_checkout():\n    return None\n\n"
        "def tagged(hook, text):\n    return text\n\n"
        "def read_payload():\n    raise RuntimeError('payload read broke')\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(copy)],
        input="{}",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0
    assert proc.stderr.strip().splitlines()[-1] == "RuntimeError: payload read broke"


def test_main_silent_on_compact(monkeypatch, capsys):
    monkeypatch.setenv("SESSION_HEALTH_VERBOSE", "1")
    down = ["  ✗ target loki [loki:3100] down"]
    probes = quiet_probes({"source": "compact"}, target_problems=lambda: down)
    assert _mod.main(**probes) == 0
    assert capsys.readouterr().out == ""


def test_main_silent_when_green(capsys):
    assert _mod.main(**quiet_probes()) == 0
    assert capsys.readouterr().out == ""


def test_main_survives_a_broken_session_scan(capsys):
    def boom(cwd):
        raise OSError("git exploded")

    assert _mod.main(**quiet_probes(other_live_sessions=boom)) == 0
    assert capsys.readouterr().out == ""


def test_main_cuts_the_agent_context_to_its_budget_and_keeps_the_health_lines(capsys):
    sessions = [f"  • worktree-fanout-{n} — {'k8s/roles/x/' * 4}" for n in range(60)]
    probes = quiet_probes(
        target_problems=lambda: ["  ✗ target loki [loki:3100] down"],
        other_live_sessions=lambda cwd: sessions,
        stale_worktree_lines=lambda repo: ["WARN: 1 merged worktree(s)"],
    )
    assert _mod.main(**probes) == 0
    out = json.loads(capsys.readouterr().out)
    context = out["hookSpecificOutput"]["additionalContext"]
    assert len(context.encode()) <= _mod.BANNER_BUDGET_BYTES
    assert "loki" in context
    assert context.splitlines()[-1].endswith("cut at the banner's 2000-byte budget")
    assert context.startswith("[session-health] ")
    assert out["systemMessage"].startswith("[session-health] ")


@pytest.fixture
def _fence_worktree_survey(fenced_calls, tmp_path, monkeypatch):
    """Keep the hook off the host's worktree pruner and its survey cache.

    A scratch `CLAUDE_CONFIG_DIR` holds a stand-in pruner, and a scratch `XDG_CACHE_HOME`
    holds a fresh, clean survey, so the hook starts no refresh and writes nothing outside
    `tmp_path`.

    A `systemctl` stub answers the live-session scan's fan-out unit queries `inactive`, the
    state of a collected batch unit, so the host's own fan-out units stay unasked.
    """
    write_exec(tmp_path / "claude" / "hooks" / "prune-worktrees.py", "#!/bin/sh\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    survey = tmp_path / "cache" / "session-health" / "worktree-survey.txt"
    survey.parent.mkdir(parents=True)
    survey.write_text("exit 0\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    stub_dir = fake_bin(
        tmp_path / "systemctl-stub", systemctl="#!/bin/sh\necho inactive\n"
    )
    monkeypatch.setenv("PATH", path_with(stub_dir))
    return fenced_calls


def test_the_hook_can_import_the_worktree_library_when_run_as_a_subprocess(
    _fence_worktree_survey,
):
    """In-process, pyproject's `pythonpath` resolves `lib` whatever path the hook inserts."""
    fenced_calls = _fence_worktree_survey
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run(
        [sys.executable, str(HOOK)],
        input='{"cwd": "%s"}' % _mod.REPO,
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert "detection is broken" not in proc.stdout, (
        "session-health.py could not import lib.worktrees or lib.git from the paths it "
        "inserts — a module moved and an insert did not follow it. Fix the path in "
        "other_live_sessions or master_moved_problems (both report through this string).\n"
        + proc.stdout
    )
    # A stub silently dropped from PATH is indistinguishable from a pass.
    recorded = fenced_calls.read_text()
    assert "curl" in recorded, (
        "the real `curl` ran instead of the stub — the PATH fence did not hold.\n"
        f"recorded calls:\n{recorded}"
    )


def test_a_broken_import_is_reported_rather_than_read_as_no_sessions(monkeypatch):
    """Reject case: when the import fails the banner says so instead of going quiet.

    `sys.modules[name] = None` is what makes `from name import ...` raise ImportError even
    after the accept case above has imported it for real, because the module stays cached.
    """
    monkeypatch.setitem(sys.modules, "lib.worktrees", None)
    lines = _mod.other_live_sessions("/nonexistent-repo-root")
    assert lines, (
        "a failed import returned no lines — indistinguishable from 'no other sessions'"
    )
    assert "other-session detection is broken" in lines[0]


def _hook_copy_with_a_broken_hooklib(tmp_path):
    """A copy of the hook whose `hooklib.service_lines` will not compile.

    Copied rather than patched because the guard runs at MODULE scope: it has already run
    for `_mod`, so only a fresh interpreter loading a fresh file can exercise it.
    """
    hooks = tmp_path / "repo" / ".claude" / "hooks"
    (hooks / "hooklib").mkdir(parents=True)
    shutil.copy(HOOK, hooks / "session-health.py")
    (hooks / "hooklib" / "worktree_lines.py").write_text("")
    (hooks / "hooklib" / "service_lines.py").write_text("def broken(:\n")
    return hooks / "session-health.py"


def test_a_hooklib_that_will_not_compile_is_named_rather_than_killing_the_banner(
    tmp_path,
):
    """A SyntaxError is not an ImportError, so an `except ImportError` alone would let one
    through.

    These modules use PEP 758 syntax, and `run-hook.sh` sends this hook's stderr to /dev/null
    and exits 0. An uncaught SyntaxError at import would take the whole banner out with nothing
    a session could see, and nothing at module scope may do that.
    """
    # `-S`: without it the venv's `.pth` supplies this checkout's `scripts/`.
    proc = subprocess.run(
        [sys.executable, "-S", str(_hook_copy_with_a_broken_hooklib(tmp_path))],
        input='{"source": "startup"}',
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0
    assert "hooklib is broken" in proc.stdout
    assert "SyntaxError" in proc.stdout
    assert "other-session detection is broken" in proc.stdout
