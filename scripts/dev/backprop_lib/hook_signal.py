"""The hook signal: Claude Code hooks that report errors, per hook matcher.

It reads Claude Code's OTEL `hook_execution_complete` events in Loki through `otelq`, as two
LogQL metric queries over the window: every run per `hook_name`, and the runs whose
`num_non_blocking_error` is not zero. A metric query returns counts, so it is not cut off by
the 5000-entry log limit. A window with no hook runs at all is unreadable, never clean.

`hook_name` is the hook event and its matcher, such as `PreToolUse:Bash`, not the script, so a
finding names the matcher and points at the settings that register its hooks. The hooks live in
the dotfiles repo, so the findings go to that register, reserved for the operator.

Permission prompts are not read: an OTEL `tool_decision` cannot tell a person's answer from a
settings rule or a headless refusal in an SDK-hosted session, so a prompt count is a proxy
(`docs/claude/review/production-backprop.md`).
"""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from dev.backprop_lib import register
from dev.backprop_lib.register import Budget, Gap, Outcome
from lib.obs_api import CLAUDE_CODE_STREAM

OTELQ = Path.home() / ".local" / "bin" / "otelq"
WINDOW_DAYS = 7
# Erroring runs of one hook matcher in WINDOW_DAYS before it is a gap.
ERROR_BUDGET = 5
SCOPE = "claude-hooks"
DOTFILES = "DanielH2018/dotfiles"
WHAT = "hook matcher(s) erroring past their weekly budget, last 7d"
_HOOK_RUNS = f'{CLAUDE_CODE_STREAM} | event_name="hook_execution_complete"'
_ERRORS = ' | num_non_blocking_error!="0"'


class Unreadable(Exception):
    """Loki could not be read through otelq, or it held no hook run in the window."""


def find_gaps(runs: dict[str, int], errors: dict[str, int], now: float) -> list[Gap]:
    """The hook matchers whose erroring runs reached ERROR_BUDGET. Pure.

    Args:
        runs: hook runs per `hook_name` in the window.
        errors: runs with a non-blocking error per `hook_name`.
        now: epoch seconds the window ends.
    """
    until = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d %H:%M")
    gaps = []
    for hook, n in errors.items():
        if n < ERROR_BUDGET:
            continue
        detail = (
            f"Claude Code's `{hook}` hooks reported a non-blocking error on {n} of "
            f"{runs.get(hook, 0)} runs in the {WINDOW_DAYS} days to {until} UTC. Its budget is "
            f"{ERROR_BUDGET}. A blocking result is a deny doing its job and is not counted.\n\n"
            f"The matcher's hooks are registered in chezmoi's `settings.base.json` and in the "
            f"server repo's `.claude/settings.json`. To see each failing run, run `otelq logs "
            f"--stream --since {WINDOW_DAYS}d --limit 200 "
            f"'{_HOOK_RUNS} | hook_name=\"{hook}\"{_ERRORS}'`."
        )
        gaps.append(
            Gap(
                name=hook,
                scope=SCOPE,
                suffix=register.TITLE_SUFFIXES["hooks"],
                starts=(now - WINDOW_DAYS * 86400,) * n,
                budget=ERROR_BUDGET,
                severity="low",
                detail=detail,
                verify=f"`backprop.py hooks` no longer lists {hook}",
                domain="cicd",
                reserve=True,
                repo=DOTFILES,
            )
        )
    gaps.sort(key=lambda g: (-g.count, g.name))
    return gaps


def runs_query(error_only: bool) -> str:
    """The LogQL count of the window's hook runs per `hook_name`, or of its erroring runs."""
    runs = _HOOK_RUNS + (_ERRORS if error_only else "")
    return f"sum by (hook_name) (count_over_time({runs} [{WINDOW_DAYS}d]))"


def _counts(error_only: bool) -> dict[str, int]:
    proc = subprocess.run(
        [str(OTELQ), "logs", runs_query(error_only)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise Unreadable(f"otelq: {proc.stderr.strip()[-200:]}")
    doc = json.loads(proc.stdout or "{}")
    if doc.get("status") != "success":
        raise Unreadable(f"otelq: status {doc.get('status')!r}")
    return {
        str(r["metric"].get("hook_name", "?")): int(float(r["value"][1]))
        for r in doc.get("data", {}).get("result", [])
    }


def run(budget: Budget, now: float) -> Outcome:
    """Settle the window's hook matchers that keep reporting errors."""
    runs = _counts(error_only=False)
    if not runs:
        raise Unreadable(f"no hook_execution_complete event in {WINDOW_DAYS}d")
    return register.settle(
        "hooks", find_gaps(runs, _counts(error_only=True), now), budget
    )
