"""Hand a landing to a lander unit, for a user who cannot land a PR itself.

The `claude` agent user's login profile sets `LAND_HANDOFF_UNIT=homelab-claude-land`. That user
has no sudo, so a landing it ran itself would fail at the deploy. Instead `land.sh` starts `<unit>@<pr>.service`, which runs land.sh as the
operator under the landing policy (`policy.py`), and reports that landing's result as its own:
the `LAND-RESULT:` line, the result line and the cause the unit wrote to its `--verdict-file`,
and land.sh's exit code (`landing_code`).
`land.py` runs the handoff inside the same `--detach` fork as a landing, so
`land.sh ... --detach && cc-wait land <pr>` works unchanged for that user.

The unit always runs `--arm-merge --await-merge` and decides the deploy itself, so a flag that
would change what lands or what deploys is refused rather than dropped.

THE UNIT'S PHASE LINES ARE RELAYED INTO THIS LOG. The unit's land.sh prints its `== N/M` phase
headers to the unit's journal, and `systemctl start` blocks for the whole landing. Without the
relay, a detached handoff's log held one `== handing ...` line for the whole run, so `cc-wait
land` reported no progress until the verdict. `land_through_unit` follows the journal while the
start blocks and copies each `== ` line, which `land_probe.read` reports as the landing's phase.
It copies nothing else: a relayed `VERDICT:`, `LAND-RESULT:` or `land:` line would displace the
one this module prints, because `detach` reads the first `VERDICT:` and `LAND-RESULT:` and the last
`land:`.
"""

import contextlib
import re
import subprocess
import threading
import time
from collections.abc import Callable, Generator, Iterable
from pathlib import Path as _Path

from deploy_tools.land_lib import verdict_map
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.ledger import Ledger, result_line
from deploy_tools.land_lib.options import Options
from deploy_tools.land_lib.outcome import (
    PENDING,
    Cause,
    Outcome,
    Verdict,
    VerdictFile,
)
from lib.exit_codes import (
    LAND_BAD_ARGS,
    LAND_FAILED,
    LAND_GAVE_UP,
    LAND_NEEDS_APPROVAL,
    LAND_SETTLED,
)

# The unit's StateDirectory parent: `<unit>@.service` writes `/var/lib/<unit>/<pr>.verdict`.
STATE_ROOT = _Path("/var/lib")
# The unit can record other codes (a signal, flock giving up), which are reported as 1.
LAND_CODES = frozenset(
    {LAND_SETTLED, LAND_FAILED, LAND_BAD_ARGS, LAND_GAVE_UP, LAND_NEEDS_APPROVAL}
)
# Above the unit's TimeoutStartSec, so systemd ends a stuck landing before this stops waiting.
START_TIMEOUT_S = 20 * 3600
# The PR numbers the lander's polkit rule lets the agent user start a unit for.
_PR_NUMBER = re.compile(r"[1-9][0-9]{0,6}")
# How long the relay's follower gets to exit after it is told to stop, before it is killed.
_FOLLOW_STOP_S = 5


def refused_flags(opts: Options) -> list[str]:
    """Each argument the unit cannot honour, as the flag the caller typed; empty when none."""
    refused = [
        flag
        for flag, value in (
            ("--tags", opts.tags),
            ("--since", opts.since),
            ("--clear-deploy-hold", opts.clear_deploy_hold),
        )
        if value
    ]
    if not _PR_NUMBER.fullmatch(opts.pr):
        refused.append(f"--pr {opts.pr} (not a PR number)")
    return refused


def _mtime(path: _Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _status(
    systemctl: Callable[..., subprocess.CompletedProcess[str]], unit: str
) -> dict:
    shown = systemctl("show", "-p", "Result", "-p", "ExecMainStatus", unit, timeout=30)
    return dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)


def landing_code(cause: str, recorded: str) -> int:
    """land.sh's exit code for a landing the unit ended.

    The unit's `SuccessExitStatus=` accepts `LAND_NEEDS_APPROVAL`. systemd then unloads the
    instance, and `systemctl show` answers 0 for it, so that code comes from the cause.

    Args:
        cause: the cause the unit's verdict file names, or "" for none.
        recorded: the unit's `ExecMainStatus`, or "" when it could not be read.
    """
    if cause == Cause.NEEDS_APPROVAL:
        return LAND_NEEDS_APPROVAL
    return {str(code): code for code in LAND_CODES}.get(recorded, LAND_FAILED)


def _relay(lines: Iterable[str]) -> None:
    """Print each `== ` phase line of `lines` as it arrives; drop every other line."""
    for line in lines:
        if line.startswith("== "):
            print(line.rstrip("\n"), flush=True)


@contextlib.contextmanager
def _relaying_phases(
    follow: Callable[[str, float], subprocess.Popen[str]] | None,
    instance: str,
    since: float,
) -> Generator[None]:
    """Relay `instance`'s phase lines for the duration of the block.

    A start that joins a unit already running relays only the phases from `since` on. The
    follower is stopped and its reader joined before the block's caller prints anything else:
    the landing leaves through `os._exit`, so a follower left running would be orphaned and
    keep writing into the log.
    """
    if follow is None:
        yield
        return
    try:
        proc = follow(instance, since)
    except OSError as exc:
        # Progress is a convenience; a missing journalctl must not stop the landing.
        print(f"== not relaying {instance}'s phases: {exc}", flush=True)
        yield
        return
    reader = threading.Thread(target=_relay, args=(proc.stdout,), daemon=True)
    reader.start()
    try:
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=_FOLLOW_STOP_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join(timeout=_FOLLOW_STOP_S)
        if proc.stdout is not None:
            proc.stdout.close()


def land_through_unit(
    pr: str,
    unit: str,
    systemctl: Callable[..., subprocess.CompletedProcess[str]],
    state_root: _Path,
    follow: Callable[[str, float], subprocess.Popen[str]] | None = None,
    wall_clock: Callable[[], float] = time.time,
) -> tuple[int, VerdictFile]:
    """Start `<unit>@<pr>.service`, wait for it, and report its landing.

    Returns land.sh's exit code and the landing's `VerdictFile`: the line `Outcome.file_line`
    gives it and the unit's cause, which `land.py` records in this user's `verdict_log`. A
    landing that stopped before the unit wrote a cause has none.

    Prints the unit's `LAND-RESULT:` and `VERDICT:` lines to stdout. When the landing stopped
    without a verdict, prints `land: <why>` to stderr, and a `LAND-RESULT:` line and a
    `VERDICT:` line of its own for an exit 1 or 75, as a landing run here would. A verdict file the unit did not write during this start is an
    earlier landing's, and is never reported as this one's.

    `follow` starts a reader of the unit's journal from a given epoch second; while the start
    blocks, its `== ` phase lines are printed here. None relays nothing.
    """
    instance = f"{unit}@{pr}.service"
    verdict = state_root / unit / f"{pr}.verdict"
    before = _mtime(verdict)
    print(
        f"== handing PR #{pr} to {instance}, which lands it as the operator", flush=True
    )
    # One second early: `--since` takes whole seconds, and a phase line in the start's own second
    # must not be missed.
    since = wall_clock() - 1
    try:
        with _relaying_phases(follow, instance, since):
            started = systemctl("start", instance, timeout=START_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return stopped(
            pr,
            LAND_GAVE_UP,
            f"gave up waiting on {instance} after {START_TIMEOUT_S // 3600}h; it may "
            f"still be running (systemctl status {instance}), and a re-run waits on it again",
            Verdict.HANDOFF_TIMEOUT,
        )
    after = _mtime(verdict)
    written = VerdictFile.parse(
        verdict.read_text() if after is not None and after != before else ""
    )
    line = written.line
    if not line or line == PENDING:
        status = _status(systemctl, instance)
        # land.sh writes PENDING first, so with no line at all the 75 is `flock`'s.
        if not line and status.get("ExecMainStatus") == str(LAND_GAVE_UP):
            return stopped(
                pr,
                LAND_GAVE_UP,
                "other landings of the agent's PRs held the lander for its whole wait, so "
                "nothing was merged",
                Verdict.HANDOFF_TIMEOUT,
            )
        why = started.stderr.strip() or (
            f"Result={status.get('Result') or '<unknown>'}"
        )
        return stopped(
            pr,
            LAND_FAILED,
            f"{instance} ended without a verdict ({why}); journalctl -u {instance}",
        )
    halted = re.fullmatch(r"STOPPED: rc=(\d+) (.*)", line, re.DOTALL)
    if halted:
        rc = int(halted.group(1))
        return stopped(
            pr,
            rc if rc in LAND_CODES else LAND_FAILED,
            halted.group(2),
            cause=written.cause,
        )
    if written.result:
        print(written.result)
    print(line)
    recorded = _status(systemctl, instance).get("ExecMainStatus", "")
    return landing_code(written.cause, recorded), written


def stopped(
    pr: str, rc: int, msg: str, verdict: str | None = None, cause: str = ""
) -> tuple[int, VerdictFile]:
    """Print the lines a landing that ended `rc` for `msg` prints; `cause` is the unit's."""
    # A STOPPED line from the unit names the PR already.
    detail = msg if msg.startswith(f"PR #{pr} ") else f"PR #{pr} — {msg}"
    outcome = Outcome(rc, detail, verdict, error=msg)
    # This process has no `Landing`: the unit's landing writes the PR's states.
    verdict_map.check(State.HANDED_OFF, outcome.verdict)
    result = result_line(Ledger(pr=pr, t_start=0.0, cause=cause), outcome)
    print(result)
    outcome.emit()
    return rc, VerdictFile(outcome.file_line(), cause, result)
