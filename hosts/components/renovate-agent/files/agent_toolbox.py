#!/usr/bin/env python3
"""Every process boundary the agent crosses, as one injectable object.

A test replaces one field of `AgentTools` and never a module attribute, which is what
`tests/repo/ratchets/test_allowlist_ratchets.py` requires of a module under test — a
`monkeypatch.setattr` on the entry module would pin its name into the test.

**This module names `renovate_agent` and `renovate_session` nowhere**, at import time or later,
which is what makes it the leaf both of them import.

Stdlib only, like the rest of the agent.
"""

from collections.abc import Callable
from dataclasses import dataclass

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from host_lib import discord_post, flush_discord_spool
from host_lib import log as host_log


# Starts the lander's verdict line for a refusal that merged nothing; the runner reads it back.
REFUSED = "REFUSED: "
# Starts such a line when only a stale base refused the head, whose SHA and a colon follow.
STALE = f"{REFUSED}stale base at "
# Starts such a line when only the primary checkout's landing code lags master's. The SHA of the
# commit the checkout needs, " at ", the head's SHA and a colon follow.
BEHIND = f"{REFUSED}landing code behind "
# Starts the dotfiles lander's line for a PR that merged while the primary checkout did not follow.
UNSYNCED = "VERDICT: unsynced "


def log(msg: str) -> None:
    host_log(msg, tag="renovate-agent")


def read_file(path: str) -> str:
    """`path`'s text, or '' when it cannot be opened. An undecodable byte reads as U+FFFD."""
    try:
        with open(path, errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def run(
    argv: list[str],
    cwd: str | None = None,
    timeout: int = 120,
    stdin_text: str | None = None,
) -> tuple[int, str]:
    """Run `argv`, returning (returncode, output). Never raises on a non-zero exit.

    The output is stdout alone on success, because gh prints notices to stderr that would break
    the parse of its answer. A failure's output is stdout, then stderr, which names the cause.

    `stdin_text`, when given, is the child's stdin; otherwise stdin is /dev/null. A secret goes
    there and never in `argv`: /proc on these hosts has no `hidepid`, so any local user can read
    a running child's command line.
    """
    try:
        p = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL if stdin_text is None else None,
            input=stdin_text,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s: {' '.join(argv)}"
    except OSError as e:
        return 127, str(e)
    return p.returncode, p.stdout if p.returncode == 0 else p.stdout + p.stderr


@dataclass(frozen=True)
class AgentTools:
    """The boundaries the census, request, crash-report and spool-flush paths cross.

    The defaults are production, so `main()` passes nothing.

    `open_prs` and `run_session` stay out: their argv is what the suite asserts on, and a field
    there would replace the builder rather than the process. `open_prs` runs its `gh` through
    `run` instead, so a fake answers the census without hiding the argv.
    """

    run: Callable[..., tuple[int, str]] = run
    discord_post: Callable[..., bool] = discord_post
    flush_discord_spool: Callable[..., bool] = flush_discord_spool
    read_file: Callable[[str], str] = read_file


TOOLS = AgentTools()
