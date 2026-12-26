"""The check, before a batch's `claude` starts, that its hooks load.

Claude Code drops a whole settings file when one hook entry in it is malformed. It prints
nothing, exits 0, and the session runs without that file's guards. `disableAllHooks` in any
settings file, `--bare` and `--safe-mode` do the same to every hook. Nobody watches a batch, so
nobody would notice.

`hook_problem` runs the batch's own command line with `--init-only`, which runs the SessionStart
hooks and exits before any model request, and asks for evidence that each settings source loaded:

    --settings   a SessionStart hook this module adds to the JSON ran
    user file    that hook's environment holds a variable only the file's `env` sets
    project file this repo's own hooks wrote a row to a scratch instructions log

A file loads whole or not at all, so one sign from a file stands for its guards. A guard that
loads and cannot run is not covered here: it asks, and a headless session refuses an ask.
"""

import json
import os
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

LOG_ENV = "CLAUDE_INSTRUCTIONS_LOG"
# `_hook_common.instructions_log_path` takes the override only under this name, in the temp dir.
LOG_NAME = "instructions.log"
# The hook that writes the row. A repo without it has no project hooks this check knows.
LOG_HOOK = Path(".claude") / "hooks" / "log-instructions.py"
# A start that is only slow, on a loaded host, gets a second try.
ATTEMPTS = 2
TIMEOUT_S = 120

type Run = Callable[..., subprocess.CompletedProcess[str]]


def user_settings_file() -> Path:
    """The settings file of the user this process runs as."""
    config = os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    return Path(config) / "settings.json"


def refusal(problem: str) -> dict:
    """The report of a session that was not started, in the shape `claude -p` prints."""
    return {
        "type": "result",
        "is_error": True,
        "subtype": "hooks did not load",
        "result": f"claude was not started, because its safety hooks did not load: {problem}. "
        "To see a malformed entry, run `claude doctor` in the batch's worktree.",
    }


def hook_problem(argv: list[str], run: Run = subprocess.run) -> str:
    """Why the `claude` command line `argv` would run without its hooks, or "" when they load.

    Run it in the directory `argv` will run in, because the project settings come from there.
    """
    problem = ""
    for _ in range(ATTEMPTS):
        problem = _problem(argv, run)
        if not problem:
            break
    return problem


def _problem(argv: list[str], run: Run) -> str:
    user_file = user_settings_file()
    try:
        user_env = json.loads(user_file.read_text()).get("env", {})
    except (OSError, ValueError) as exc:
        return f"{user_file} is unreadable: {exc}"
    with tempfile.TemporaryDirectory(prefix="hook-proof-") as tmp:
        names, log = Path(tmp) / "env-names", Path(tmp) / LOG_NAME
        settings = _with_canary(json.loads(_option(argv, "--settings") or "{}"), names)
        user_only = sorted(set(user_env) - set(settings["env"]))
        unset = [arg for name in user_only for arg in ("-u", name)]
        command = ["env", *unset, f"{LOG_ENV}={log}", *_init_only(argv, settings)]
        try:
            done = run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return f"the start-up hooks did not finish in {TIMEOUT_S}s"
        if not names.exists():
            said = done.stderr.strip()[-500:]
            return (
                f"no hook from --settings ran (exit {done.returncode}) {said}".strip()
            )
        if not set(user_only) & set(names.read_text().split()):
            return f"Claude Code did not load {user_file}"
        sources = _option(argv, "--setting-sources")
        project = not sources or "project" in sources.split(",")
        if project and LOG_HOOK.is_file() and not log.exists():
            return f"Claude Code did not load {Path.cwd()}/.claude/settings.json"
    return ""


def _option(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1] if flag in argv else ""


def _with_canary(settings: dict, names: Path) -> dict:
    """`settings` with a SessionStart hook that writes its environment's variable names.

    Names only: the values can be secrets. The run exports no telemetry, because it would count
    as a session of its own.
    """
    canary = {
        "type": "command",
        "command": f"bash -c 'compgen -e > \"$0\"' {shlex.quote(str(names))}",
    }
    hooks = settings.get("hooks", {})
    starts = [*hooks.get("SessionStart", []), {"hooks": [canary]}]
    env = {**settings.get("env", {}), "CLAUDE_CODE_ENABLE_TELEMETRY": "0"}
    return {**settings, "env": env, "hooks": {**hooks, "SessionStart": starts}}


def _init_only(argv: list[str], settings: dict) -> list[str]:
    """`argv` with `settings`, stopping after the start-up hooks and resuming no session."""
    kept = list(argv)
    for flag in ("--settings", "--resume"):
        if flag in kept:
            at = kept.index(flag)
            del kept[at : at + 2]
    return [*kept, "--settings", json.dumps(settings), "--init-only"]
