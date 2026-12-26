#!/usr/bin/env python3
"""Tests for the instructions-log rows session-health.py writes at SessionStart.

Claude Code fires no InstructionsLoaded event for the auto-memory `MEMORY.md` or for the
active output style, so without these rows `fact_status.py report` under-counts each session's
at-start bytes. The test runs main() under a scratch HOME and a scratch instructions log.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from _session_health import hook, quiet_probes
from lib.git_testing import git, init_repo
from lib.repo_paths import REPO

_HOOKS = REPO / ".claude" / "hooks"
sys.path.insert(0, str(_HOOKS))

from _hook_common import INSTRUCTIONS_LOG_ENV, primary_checkout  # noqa: E402  (after the path insert)


_FACT_STATUS = REPO / "scripts" / "dev" / "fact_status.py"
_SESSION = "cccccccc-4656"
_STYLE = "probe-style"


def _log_session(tmp_path, monkeypatch) -> tuple[Path, int]:
    """The log main() writes for a startup, and the bytes of the two files it must row."""
    home = tmp_path / "home"
    primary = primary_checkout(str(_HOOKS))
    assert primary, "the suite must run inside a git checkout"
    # Claude Code's project directory name: every non-alphanumeric character becomes `-`.
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(primary))
    styles = home / ".claude" / "output-styles"
    files = {
        home / ".claude" / "projects" / slug / "memory" / "MEMORY.md": "m" * 4000,
        styles / f"{_STYLE}.md": f"---\nname: {_STYLE}\n---\n" + "s" * 1500,
    }
    # The settings do not name this one, so a hook that rows every style is caught.
    unused = {styles / "unused-style.md": "---\nname: unused-style\n---\n" + "u" * 700}
    settings = {home / ".claude" / "settings.json": json.dumps({"outputStyle": _STYLE})}
    for path, text in (files | unused | settings).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    log = tmp_path / "instructions.log"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(INSTRUCTIONS_LOG_ENV, str(log))
    cwd = str(REPO)
    monkeypatch.chdir(cwd)
    payload = {"source": "startup", "session_id": _SESSION, "cwd": cwd}
    assert hook.main(**quiet_probes(payload)) == 0
    return log, sum(len(text) for text in files.values())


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
    log, expected = _log_session(tmp_path, monkeypatch)
    sessions = _report_sessions(tmp_path, log)
    assert sessions.get(_SESSION[:8], {}).get("start_bytes") == expected, sessions
