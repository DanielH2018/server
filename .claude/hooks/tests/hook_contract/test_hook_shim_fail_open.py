"""Every registered hook's `cd /home/ubuntu/server || …` arm, run as settings.json writes it.

A hook that cannot change into the repo fails open (exit 0, normal permission flow), which is
defensible for a permission hook: a broken guard must not brick every tool call. For the DENY/ASK
guards a silent exit 0 is still an allow, so their `cd` arm emits an `ask` decision naming the
hook. `bash-pretool` stands in front of several PreToolUse:Bash guards, so its `ask` reason names
every deny guard it stands in front of.

Every registration runs `run-hook.sh <name> <flags>`, and the posture a session gets is the
flags `settings.json` passes the runner. This file runs each registered command as written
against a runner whose `cd` target does not exist: the deny guards must ask, and every other
hook must stay silent. `test_run_hook.py` covers the flags one at a time, and pins the runner's
`# DECIDED:` marker.

The deny guards also carry `GUARD_SUFFIX` after the runner call, because a session whose
`$CLAUDE_PROJECT_DIR` was deleted has no runner left to ask from. The last tests here run
those commands under `/bin/sh`, the way the harness does.

Run: uv run pytest .claude/hooks/tests/hook_contract/test_hook_shim_fail_open.py
"""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
from test_run_hook import _variant_runner

from lib.proc_testing import write_exec

HOOKS = Path(__file__).resolve().parents[2]

MERGED_DENY_GUARDS = ("block-protected-bash", "block-footguns")

# DECIDED: `$CLAUDE_PROJECT_DIR`, so each session runs the hooks its own checkout carries. The cost
# is that a half-finished edit to a hook can disable that session's own guard, which is accepted
# because these hooks stop footguns and are not a boundary against the session itself.
RUNNER = '"$CLAUDE_PROJECT_DIR"/.claude/hooks/run-hook.sh'

# A missing runner exits 127 under `/bin/sh`, and the harness treats every exit but 2 as
# non-blocking. The suffix denies only when the runner is not executable; every other exit passes
# through. Written for dash, so no `[[` and no `$(...)`.
#
# DECIDED: guards only. On `Stop`, exit 2 means "keep working", so a missing script would
# trap the session in a loop it cannot leave.
GUARD_SUFFIX = (
    ' || {{ rc=$?; [ -x "$CLAUDE_PROJECT_DIR"/.claude/hooks/run-hook.sh ] && exit $rc;'
    ' echo "[{name}] $CLAUDE_PROJECT_DIR/.claude/hooks/run-hook.sh is missing'
    " or not executable (exit $rc), so this call was checked by none of: {guards}. The"
    ' checkout this session started in is gone; restart the session from a live checkout."'
    " >&2; exit 2; }}"
)

# The harness runs no hook for an event name it does not know, and it never runs a hook whose
# `if` stands on an event outside `IF_EVENTS`. Neither mistake prints anything.
EVENTS = frozenset(
    {
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "InstructionsLoaded",
        "SessionStart",
    }
)
IF_EVENTS = frozenset(
    {
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "PermissionRequest",
        "PermissionDenied",
    }
)


HOOK_SETTINGS = json.loads(
    (HOOKS.parent / "settings.json").read_text(encoding="utf-8")
)["hooks"]


def silent_events(hooks: dict) -> list[str]:
    """Each event in a `hooks` object on which some registered hook would never run."""
    return [f"{event}: unknown event" for event in hooks if event not in EVENTS] + [
        f"{event}: `if` is not evaluated here"
        for event, groups in hooks.items()
        if event not in IF_EVENTS and any("if" in h for g in groups for h in g["hooks"])
    ]


def _commands() -> dict[str, str]:
    """`{hook name: command}` for every hook `settings.json` registers, as written."""
    out: dict[str, str] = {}
    for groups in HOOK_SETTINGS.values():
        for group in groups:
            for hook in group["hooks"]:
                out[shlex.split(hook["command"])[1]] = hook["command"]
    return out


def _registered() -> dict[str, list[str]]:
    """`{hook name: runner flags}`, with a guard's missing-runner suffix cut off."""
    out: dict[str, list[str]] = {}
    for command in COMMANDS.values():
        assert command.startswith(f"{RUNNER} "), command
        _, name, *flags = shlex.split(command.split(" || ", 1)[0])
        out[name] = flags
    return out


COMMANDS = _commands()
REGISTERED = _registered()
ASKING = frozenset({"bash-pretool", "block-protected-edits"})


def test_the_registered_census_is_non_vacuous():
    assert set(REGISTERED) == {
        "auto-mode-bridge",
        "bash-pretool",
        "block-protected-edits",
        "log-instructions",
        "session-health",
    }
    asking = {
        name
        for name, flags in REGISTERED.items()
        if any(f.split("=")[0] == "--ask-on-cd" for f in flags)
    }
    assert asking == ASKING


def test_every_registered_hook_is_on_an_event_that_runs_it():
    assert silent_events(HOOK_SETTINGS) == []


def test_reject_a_misspelled_event_and_an_if_the_harness_ignores():
    hook = {"command": "x", "if": "Bash(git push*)"}
    assert silent_events({"PreToolUze": [{"hooks": [{"command": "x"}]}]}) == [
        "PreToolUze: unknown event"
    ]
    assert silent_events({"SessionStart": [{"hooks": [hook]}]}) == [
        "SessionStart: `if` is not evaluated here"
    ]


@pytest.mark.parametrize("name", sorted(ASKING))
def test_reject_a_registered_deny_guard_that_cannot_cd_asks(tmp_path, name):
    runner = _variant_runner(tmp_path, str(tmp_path / "does-not-exist"))
    proc = subprocess.run(
        ["bash", str(runner), name, *REGISTERED[name]],
        input="",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "ask"
    assert name in out["permissionDecisionReason"]
    if name == "bash-pretool":
        for guard in MERGED_DENY_GUARDS:
            assert guard in out["permissionDecisionReason"], guard


@pytest.mark.parametrize("name", sorted(set(REGISTERED) - ASKING))
def test_accept_a_registered_non_deny_hook_that_cannot_cd_stays_silent(tmp_path, name):
    """The near miss: an `ask` from a pass-through hook would be a prompt the design never
    makes. The quiet hooks never `cd`, so for them this is a run that reaches no `.py`."""
    runner = _variant_runner(tmp_path, str(tmp_path / "does-not-exist"))
    proc = subprocess.run(
        ["bash", str(runner), name, *REGISTERED[name]],
        input="",
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""


def _run_as_the_harness(command: str, project_dir: Path, rc: int = 0):
    """Run a registered command under `/bin/sh -c`, the shell Claude Code runs hooks in."""
    return subprocess.run(
        ["/bin/sh", "-c", command],
        input="",
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(project_dir), "STUB_RC": str(rc)},
    )


def _stub_checkout(tmp_path: Path) -> Path:
    """A checkout whose runner exits `$STUB_RC`, standing in for a live session's."""
    write_exec(
        tmp_path / "live" / ".claude" / "hooks" / "run-hook.sh",
        '#!/bin/sh\nexit "$STUB_RC"\n',
    )
    return tmp_path / "live"


def test_only_the_deny_guards_carry_the_missing_runner_suffix():
    for name, command in COMMANDS.items():
        call = " ".join([RUNNER, name, *REGISTERED[name]])
        guards = [f.partition("=")[2] for f in REGISTERED[name] if "ask-on-cd" in f]
        suffix = GUARD_SUFFIX.format(name=name, guards="".join(guards) or name)
        assert command == (call + suffix if name in ASKING else call)


@pytest.mark.parametrize("name", sorted(ASKING))
def test_reject_a_deny_guard_whose_project_dir_is_gone_exits_2(tmp_path, name):
    """Bare, `/bin/sh` exits 127 here, which the harness lets through."""
    proc = _run_as_the_harness(COMMANDS[name], tmp_path / "gone")
    assert proc.returncode == 2, proc.stderr
    assert f"[{name}] " in proc.stderr
    assert "exit 127" in proc.stderr
    if name == "bash-pretool":
        for guard in MERGED_DENY_GUARDS:
            assert guard in proc.stderr, guard


@pytest.mark.parametrize("name", sorted(ASKING))
@pytest.mark.parametrize("rc", [0, 2, 127])
def test_accept_a_deny_guard_with_a_live_runner_passes_its_exit_through(
    tmp_path, name, rc
):
    """An allow stays an allow and a deny a deny. A missing `uv`, 127 from the runner's own
    `exec`, stays the fail-open that `run-hook.sh`'s `# DECIDED:` documents."""
    proc = _run_as_the_harness(COMMANDS[name], _stub_checkout(tmp_path), rc)
    assert proc.returncode == rc, proc.stderr
    assert proc.stderr == ""
