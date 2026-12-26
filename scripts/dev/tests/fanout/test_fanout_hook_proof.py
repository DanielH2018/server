"""A batch starts no `claude` whose hooks did not load.

`FakeClaude` runs the SessionStart hook the check adds, in the environment Claude Code would
give it, so the hook's own shell quoting is exercised.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_hook_proof.py
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from _review_fakes import _pipeline, _report

from dev.fanout_lib import telemetry
from dev.fanout_lib.hook_proof import (
    ATTEMPTS,
    LOG_ENV,
    LOG_HOOK,
    LOG_NAME,
    hook_problem,
)
from lib.repo_paths import REPO

USER_ENV = {"USER_ONLY": "1", "SHARED": "user"}
ARGV = ["claude", "-p", "--settings", json.dumps({"env": {"SHARED": "batch"}})]


class FakeClaude:
    """A `claude --init-only` that loads only the settings sources in `loads`."""

    def __init__(self, *loads, slow_starts=0):
        self.loads = loads
        self.slow_starts = slow_starts
        self.commands = []

    def __call__(self, command, timeout, **_):
        self.commands.append(command)
        if len(self.commands) <= self.slow_starts:
            raise subprocess.TimeoutExpired(command, timeout)
        settings = json.loads(command[command.index("--settings") + 1])
        env = {"PATH": os.environ["PATH"], **settings["env"]}
        # What the caller's environment held and `env -u` did not remove.
        unset = [command[i + 1] for i, arg in enumerate(command) if arg == "-u"]
        env |= {
            k: os.environ[k] for k in USER_ENV if k in os.environ and k not in unset
        }
        if "user" in self.loads:
            env |= USER_ENV
        if "cli" in self.loads:
            hook = settings["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
            subprocess.run(hook, shell=True, env=env, check=True, timeout=30)
        if "project" in self.loads:
            assigned = next(a for a in command if a.startswith(f"{LOG_ENV}="))
            Path(assigned.partition("=")[2]).write_text("row\n")
        return subprocess.CompletedProcess(command, 0, "", "")


@pytest.fixture(autouse=True)
def batch_worktree(tmp_path, monkeypatch):
    """The cwd is a worktree with this repo's hooks, and the user's settings are a fake."""
    config = tmp_path / "config"
    config.mkdir()
    (config / "settings.json").write_text(json.dumps({"env": USER_ENV}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    worktree = tmp_path / "worktree"
    (worktree / LOG_HOOK).parent.mkdir(parents=True)
    (worktree / LOG_HOOK).touch()
    monkeypatch.chdir(worktree)
    return worktree


def test_a_session_that_loads_every_file_is_clean():
    assert hook_problem(ARGV, FakeClaude("cli", "user", "project")) == ""


@pytest.mark.parametrize(
    ("loads", "named"),
    [
        ((), "no hook from --settings ran"),
        (("user", "project"), "no hook from --settings ran"),
        (("cli", "project"), "config/settings.json"),
        (("cli", "user"), "worktree/.claude/settings.json"),
    ],
    ids=["hooks-off", "cli-dropped", "user-dropped", "project-dropped"],
)
def test_a_settings_source_that_did_not_load_is_flagged(loads, named, monkeypatch):
    # A batch launched from a Claude session inherits what that session's user file set.
    monkeypatch.setenv("USER_ONLY", "inherited")
    assert named in hook_problem(ARGV, FakeClaude(*loads))


def test_a_user_file_that_is_not_json_is_flagged(tmp_path):
    (tmp_path / "config" / "settings.json").write_text("{")
    problem = hook_problem(ARGV, FakeClaude("cli", "user", "project"))
    assert "config/settings.json is unreadable" in problem


def test_a_session_with_no_project_hooks_owes_no_project_row(batch_worktree):
    """A review phase loads only the user source, and another repo has no such hooks."""
    held = [*ARGV, "--setting-sources", "user"]
    assert hook_problem(held, FakeClaude("cli", "user")) == ""
    (batch_worktree / LOG_HOOK).unlink()
    assert hook_problem(ARGV, FakeClaude("cli", "user")) == ""


def test_one_slow_start_is_tried_again():
    everything = ("cli", "user", "project")
    assert hook_problem(ARGV, FakeClaude(*everything, slow_starts=1)) == ""
    stuck = FakeClaude(*everything, slow_starts=ATTEMPTS)
    assert "did not finish" in hook_problem(ARGV, stuck)


def test_the_check_resumes_no_session_and_starts_none():
    claude = FakeClaude("cli", "user", "project")
    hook_problem([*ARGV, "--resume", "abc", "--effort", "high"], claude)
    (command,) = claude.commands
    assert "--resume" not in command and "abc" not in command
    assert command[-1] == "--init-only"
    assert command[command.index("--effort") + 1] == "high"


def test_this_repos_instructions_hook_writes_the_row_the_check_reads():
    """The check rests on this hook; without its row every server batch would be refused."""
    settings = json.loads((REPO / ".claude" / "settings.json").read_text())
    assert LOG_HOOK.stem in json.dumps(settings["hooks"]["InstructionsLoaded"])
    payload = {
        "hook_event_name": "InstructionsLoaded",
        "session_id": "0",
        "file_path": str(REPO / "CLAUDE.md"),
        "memory_type": "Project",
        "load_reason": "session_start",
    }
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / LOG_NAME
        subprocess.run(
            [REPO / ".claude" / "hooks" / "run-hook.sh", LOG_HOOK.stem],
            input=json.dumps(payload),
            text=True,
            check=True,
            timeout=60,
            env={**os.environ, LOG_ENV: str(log)},
        )
        assert "CLAUDE.md" in log.read_text()


def test_a_plain_batch_whose_hooks_did_not_load_reports_failed_and_starts_nothing(
    capsys,
):
    started = []
    with pytest.raises(SystemExit) as stopped:
        telemetry.main(
            ["1345", *ARGV],
            execvp=lambda *argv: started.append(argv),
            prove=lambda argv: f"{argv[0]} dropped a file",
        )
    assert stopped.value.code == 1 and started == []
    report = json.loads(capsys.readouterr().out)
    assert report["is_error"] and "claude dropped a file" in report["result"]


def test_a_review_batch_whose_hooks_did_not_load_ends_at_its_first_phase(tmp_path):
    pipeline, run = _pipeline(
        tmp_path, [_report("unused")], prove=lambda argv: "a file was dropped"
    )
    report = pipeline.run_all()
    assert report["is_error"] and "a file was dropped" in report["result"]
    assert run.claude == []
