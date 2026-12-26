#!/usr/bin/env python3
"""Tests for the instructions-log rows session-health.py writes at SessionStart.

Claude Code fires no InstructionsLoaded event for the auto-memory `MEMORY.md` or for the
active output style, so log-instructions.py never rows them and `fact_status.py report`
under-counts each session's at-start bytes. The SessionStart hook rows both instead.

Each test runs main() in-process with every probe faked, as `test_session_health.py`'s
`_run_main` does, under a scratch HOME and a scratch instructions log. The primary checkout
is the hook's own answer, `_hook_common.primary_checkout()`, so the test and the hook name
the same memory directory whether the suite runs in a linked worktree or a plain clone.

Run: uv run pytest .claude/hooks/tests/session_health/test_session_health_instructions.py
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from lib.git_testing import git, init_repo

_HOOKS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_HOOKS))

from _hook_common import INSTRUCTIONS_LOG_ENV, parse_payload, primary_checkout  # noqa: E402  (after the path insert)

_spec = importlib.util.spec_from_file_location(
    "session_health_instructions", _HOOKS / "session-health.py"
)
assert _spec and _spec.loader, "spec_from_file_location found no loader"
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

_FACT_STATUS = _HOOKS.parents[1] / "scripts" / "dev" / "fact_status.py"
_SESSION = "cccccccc-4656"
_STYLE = "probe-style"


def _slug(path):
    """Claude Code's project directory name: every non-alphanumeric character becomes `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _memory_file(home, checkout):
    return home / ".claude" / "projects" / _slug(checkout) / "memory" / "MEMORY.md"


def _session(
    tmp_path, monkeypatch, memory_bytes=4000, style_bytes=1500, source="startup"
):
    """A scratch HOME holding MEMORY.md for the primary checkout and the configured style.

    Returns (home, log, memory, style). The session's cwd is this checkout, which is a linked
    worktree when the suite runs from one. Both files are ASCII, so a size is a byte count.
    """
    home = tmp_path / "home"
    primary = primary_checkout(str(_HOOKS))
    assert primary, "the suite must run inside a git checkout"
    memory = _memory_file(home, os.path.realpath(primary))
    # In a plain clone the worktree test's decoy already holds this directory.
    memory.parent.mkdir(parents=True, exist_ok=True)
    memory.write_bytes(b"- [m](m.md) - pointer\n" + b"m" * (memory_bytes - 22))
    styles = home / ".claude" / "output-styles"
    styles.mkdir(parents=True)
    style = styles / f"{_STYLE}.md"
    head = f"---\nname: {_STYLE}\ndescription: probe\n---\n".encode()
    style.write_bytes(head + b"s" * (style_bytes - len(head)))
    # A second style the settings do not name, so a hook that rows every style is caught.
    (styles / "unused-style.md").write_bytes(
        b"---\nname: unused-style\n---\n" + b"u" * 700
    )
    (home / ".claude" / "settings.json").write_text(json.dumps({"outputStyle": _STYLE}))

    log = tmp_path / "instructions.log"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(INSTRUCTIONS_LOG_ENV, str(log))
    cwd = str(_HOOKS.parents[1])
    monkeypatch.chdir(cwd)
    payload = {"source": source, "session_id": _SESSION, "cwd": cwd}
    assert (
        _mod.main(
            read_payload=lambda: parse_payload(payload),
            target_problems=lambda: [],
            master_moved_problems=lambda: [],
            dirty_primary_problems=lambda: [],
            other_live_sessions=lambda cwd: [],
            unlabelled_worktree_lines=lambda cwd: [],
            stale_worktree_lines=lambda repo: [],
            remote_fanout_lines=lambda: [],
        )
        == 0
    )
    return home, log, memory, style


def _report_sessions(tmp_path, log):
    """`fact_status.py report --json`'s sessions over `log`, keyed by the 8-char session id."""
    repo = init_repo(tmp_path / "repo")
    (repo / "CLAUDE.md").write_text("## Style\nwhy, not what.\n")
    (repo / "docs").mkdir()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "i", "--no-gpg-sign")

    out = subprocess.run(
        [sys.executable, str(_FACT_STATUS), "report", "--repo", str(repo)]
        + ["--log", str(log), "--json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return {s["session"]: s for s in json.loads(out)["sessions"]}


def test_report_counts_memory_and_output_style_in_the_session_start_total(
    tmp_path, monkeypatch
):
    _home, log, memory, style = _session(tmp_path, monkeypatch)
    sessions = _report_sessions(tmp_path, log)
    expected = memory.stat().st_size + style.stat().st_size
    assert sessions.get(_SESSION[:8], {}).get("start_bytes") == expected, sessions
