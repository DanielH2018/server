"""The OTEL resource attributes a fan-out batch's `claude -p` runs under.

Claude Code's telemetry reaches Prometheus with each resource attribute as a label, dots
turned to underscores. `session_kind` splits spend, tokens and tool failures by what started
a session, and `fanout_batch` and `fanout_phase` split a fan-out batch's further.

Claude Code applies a settings `env` over the process environment and replaces the whole
`OTEL_RESOURCE_ATTRIBUTES` string, so each fan-out session gets the value both in the
environment and in `--settings` (`labelled`). That value merges the user's own attributes in
(`merged_attributes`), which only the host that runs the session can read. A plain batch's
unit therefore runs this file as its command, in front of `claude -p`:

    telemetry.py <batch> claude -p ...
"""

import json
import os
import sys
import time
from collections.abc import Callable
from enum import StrEnum

from dev.fanout_lib.hook_proof import hook_problem, refusal, user_settings_file
from dev.fanout_lib.update_wait import wait_for_update
from lib.cli_help import answer_help

ATTRIBUTES_ENV = "OTEL_RESOURCE_ATTRIBUTES"


class SessionKind(StrEnum):
    """The `session.kind` values. A session no launcher labels carries no such label.

    `probe.py claude-spend` splits the unlabelled desktop sessions by a Loki join.

    `REMOTE_CONTROL` is set by the claude-code host component's `claude-rc.service.j2`.
    `TRIAGE` and `RENOVATE` are set by the unattended sessions' settings overlays,
    `claude-triage-settings-overlay.json` and the renovate-agent component's
    `claude-settings-overlay.json`.
    """

    FANOUT_BATCH = "fanout-batch"
    FANOUT_REVIEW = "fanout-review"
    REMOTE_CONTROL = "remote-control"
    TRIAGE = "triage"
    RENOVATE = "renovate"


def merged_attributes(*labels: str) -> str:
    """The `OTEL_RESOURCE_ATTRIBUTES` value a session on this host runs under, ending in `labels`.

    The user's settings value comes first, then this process's environment value, then
    `labels`; a later value for a key replaces an earlier one. The settings value has to be
    read here because the `--settings` copy `labelled` writes outranks it, so the agent
    user's `process.owner=claude` would otherwise be lost.
    """
    try:
        from_settings = json.loads(user_settings_file().read_text())["env"][
            ATTRIBUTES_ENV
        ]
    except OSError, ValueError, KeyError, TypeError:
        from_settings = ""
    attributes: dict[str, str] = {}
    for pair in (
        *str(from_settings).split(","),
        *os.environ.get(ATTRIBUTES_ENV, "").split(","),
        *labels,
    ):
        key, _, value = pair.partition("=")
        if key.strip():
            attributes[key.strip()] = value
    return ",".join(f"{k}={v}" for k, v in attributes.items())


def batch_attributes(batch: str) -> str:
    """The `OTEL_RESOURCE_ATTRIBUTES=` assignment a plain batch's `claude -p` runs under."""
    return f"{ATTRIBUTES_ENV}=" + merged_attributes(
        f"session.kind={SessionKind.FANOUT_BATCH}", f"fanout.batch={batch}"
    )


def otel_attributes(batch: str, phase: str) -> str:
    """The `OTEL_RESOURCE_ATTRIBUTES=` assignment one review phase's `claude -p` runs under."""
    return f"{ATTRIBUTES_ENV}=" + merged_attributes(
        f"session.kind={SessionKind.FANOUT_REVIEW}",
        f"fanout.batch={batch}",
        f"fanout.phase={phase}",
    )


def labelled(argv: list[str], assignment: str) -> list[str]:
    """`argv` run under the env `assignment`, which its `--settings` env carries as well.

    Claude Code applies a settings `env` over the process environment and replaces the whole
    value, so the user's own `OTEL_RESOURCE_ATTRIBUTES` would displace the batch labels that
    `env` sets. A `--settings` value outranks the user's settings, as
    `review.held_hooks.with_batch_env`'s worker cap relies on.
    """
    if "--settings" not in argv:
        return ["env", assignment, *argv]
    name, _, value = assignment.partition("=")
    at = argv.index("--settings") + 1
    settings = json.loads(argv[at])
    settings["env"] = {**settings.get("env", {}), name: value}
    return ["env", assignment, *argv[:at], json.dumps(settings), *argv[at + 1 :]]


def main(
    argv: list[str],
    execvp: Callable[[str, list[str]], object] = os.execvp,
    sleep: Callable[[float], None] = time.sleep,
    prove: Callable[[list[str]], str] = hook_problem,
) -> None:
    """Replace this process with `argv[1:]`, labelled as plain batch `argv[0]`.

    It first waits out a Claude Code update (`update_wait.wait_for_update`). When `prove` says the
    session would run without its hooks, it prints a failed report and exits 1 instead.
    """
    answer_help(__doc__, argv[:1])
    batch, *command = argv
    labelled_argv = labelled(command, batch_attributes(batch))
    wait_for_update(sleep)
    if problem := prove(command):
        print(json.dumps(refusal(problem)))
        sys.exit(1)
    execvp(labelled_argv[0], labelled_argv)


if __name__ == "__main__":
    main(sys.argv[1:])
