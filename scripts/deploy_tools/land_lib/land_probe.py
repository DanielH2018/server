#!/usr/bin/env python3
"""The `land` source for cc-wait: one detached landing's state, read from its log.

`cc-wait land <pr>` runs this through `.claude/wait-sources/land`. cc-wait owns the loop, the
budget and the output; this answers one question per call: where is this landing now?

    land_probe.py --describe <pr> [--log PATH | --log-dir DIR]   # terminal states, as JSON
    land_probe.py <pr> [--log PATH | --log-dir DIR]              # the state now, one JSON line

The contract is https://github.com/DanielH2018/dotfiles/blob/main/docs/specs/2026-10-04-cc-wait-design.md.

WHICH LANDING. `--log` names it exactly, and `land.sh --detach` prints the command with it.
Without `--log`, the newest `land<pr>-*.log` in `--log-dir` (default: where `land.sh --detach`
writes, `detach.log_path`'s directory) is the landing. `land.sh --detach` creates the log before
it returns, so a wait chained after it never reads an earlier landing of the same PR.

THE EXIT CODE IS THE AUTHORITY, as it is for `detach.py`: a recorded `.rc` ends the wait with
land.sh's own code, and the `VERDICT:` line is the detail. The one exception is 75. land.sh
exits 75 for "gave up waiting; re-run land.sh", but cc-wait keeps 75 for "re-run this wait", so
a landing that gave up ends the wait with 3 instead, and its verdict line says which give-up it
was.

DEFERRED IS NOT A GIVE-UP. land.sh also exits 75 for `deferred` on a host whose
updater has yet to apply its package, where nothing is wrong and re-running land.sh achieves
nothing the updater does not. That ends the wait as `deferred`, exit 4, so a caller can tell it
from a resume point without reading the verdict text. A `deferred` whose log carries
cause `promote-timeout` on its `LAND-RESULT:` line stays `gave-up`: no promotion covered a tag
Flux applies, and a publish refusal does not clear on its own. So does one with cause
`gate-unreadable`: the health gate could not read its store, or the promotion wait found no
kubectl or kubeconfig, and nothing gates health again. So does one with cause
`gate-stale`: the gate's tree was older than `origin/master`. So does one with cause
`updater-not-due`: the host's updater is not armed or not due inside the wait, and starting it
needs the operator. The cause decides, never the note beside it; a log from before
`LAND-RESULT:` existed falls back to the notes.

THE NEXT ACTION ENDS THE DETAIL. cc-wait prints only the state and the detail, so a landing whose
`LAND-RESULT:` line carries `next` ends the detail with `; next=<action>`, its `outcome.NEXT` row.
"""

import json
import re
import sys
from enum import StrEnum
from pathlib import Path

from deploy_tools.land_lib import detach
from deploy_tools.land_lib.outcome import (
    NEXT,
    PROMOTE_TIMEOUT_NOTE,
    Next,
    STALE_GATE_NOTE,
    UNREADABLE_GATE_NOTE,
    Verdict,
)
from lib.cli_help import ArgumentParser, refuse_help_under_describe
from lib.wait_reading import Reading


class State(StrEnum):
    LANDED = "landed"
    FAILED = "failed"
    BAD_ARGUMENTS = "bad-arguments"
    GAVE_UP = "gave-up"
    DEFERRED = "deferred"
    DIED = "died"
    RUNNING = "running"


# land.sh's exit code -> the state that ends the wait. Every code land.sh documents is here.
_STATE_BY_RC = {
    0: State.LANDED,
    1: State.FAILED,
    64: State.BAD_ARGUMENTS,
    75: State.GAVE_UP,
    77: State.FAILED,
}

# `gave-up` is land.sh's 75, remapped; `deferred` is the one 75 that is not a resume point.
TERMINAL: dict[State, int] = {
    State.LANDED: 0,
    State.FAILED: 1,
    State.BAD_ARGUMENTS: 64,
    State.GAVE_UP: 3,
    State.DEFERRED: 4,
    State.DIED: 1,
}

_VERDICT_TOKEN = re.compile(r"^VERDICT: (\S+)")
# The note's first line is enough to find it, and survives a rewrap of the rest.
_PROMOTE_TIMEOUT = PROMOTE_TIMEOUT_NOTE.splitlines()[0].strip()
_UNREADABLE_GATE = UNREADABLE_GATE_NOTE.splitlines()[0].strip()
_STALE_GATE = STALE_GATE_NOTE.splitlines()[0].strip()
# The causes beside `deferred` that nothing clears on its own.
_GIVE_UP_CAUSES = frozenset(
    cause
    for (verdict, cause), action in NEXT.items()
    if verdict == Verdict.DEFERRED and cause is not None and action != Next.DONE
)

# A landing's phase lines: `== 4/6  deploying ...`. The newest one is the progress detail.
_PHASE = re.compile(r"^== (.+)$", re.MULTILINE)


class NoLanding(Exception):
    """No log exists for the landing the arguments name."""


def find_log(pr: str, log: str, log_dir: str) -> Path:
    """The log of the landing the arguments name.

    Raises:
      NoLanding: `--log` names a missing file, `--log-dir` holds no log for `pr`, or the
        default directory is not this user's (`detach.default_log_dir`).
    """
    if log:
        path = Path(log)
        if not path.exists():
            raise NoLanding(f"{path} does not exist")
        return path
    try:
        base = Path(log_dir) if log_dir else detach.default_log_dir()
    except detach.UntrustedLogDir as refused:
        raise NoLanding(str(refused)) from refused
    logs = sorted(base.glob(f"land{pr}-*.log"))
    if not logs:
        raise NoLanding(f"no land{pr}-*.log in {base}")
    return logs[-1]


def describe(log: Path) -> dict:
    return {"terminal": TERMINAL, "watch": [str(log.parent)], "interval_s": 10}


def read(log: Path, now: float | None = None) -> Reading[State]:
    """The landing's state: terminal once it recorded a code, or once it died without one."""
    code = detach.recorded_code(log)
    if code is None:
        pid = detach.recorded_pid(log)
        # Only a landing killed mid-run leaves neither a live pid nor a recorded code.
        if pid is not None and not detach.alive(pid):
            code = detach.recorded_code(log)
            if code is None:
                return Reading(
                    State.DIED,
                    f"the landing (pid {pid}) died without recording an exit code; "
                    f"read {log}",
                )
        # No pid and no code past the start grace: nothing will ever write the code.
        if pid is None and detach.never_started(log, now):
            return Reading(
                State.DIED,
                f"the landing recorded neither a pid nor an exit code and its log has "
                f"not changed for {detach.START_GRACE_S}s: it never started; read {log}",
            )
    if code is not None:
        # A stop that names no verdict (64) leaves its reason only on the `land:` line.
        error = detach.error_in(log)
        verdict = (
            detach.verdict_in(log)
            or (error and f"{error}; read {log}")
            or f"no VERDICT line; read {log}"
        )
        state = _STATE_BY_RC.get(code, State.FAILED)
        if state == State.GAVE_UP and _is_plain_deferral(log, verdict):
            state = State.DEFERRED
        detail = verdict if code in _STATE_BY_RC else f"exit code {code}: {verdict}"
        action = (detach.result_in(log) or {}).get("next")
        if action:
            detail += f"; next={action}"
        return Reading(state, detail)
    phases = _PHASE.findall(log.read_text(errors="replace"))
    return Reading(State.RUNNING, " ".join(phases[-1].split()) if phases else str(log))


def _is_plain_deferral(log: Path, verdict: str) -> bool:
    """Whether a landing's 75 is `deferred` with no give-up cause; a log without one, no note."""
    result = detach.result_in(log)
    if result is not None:
        return (
            result.get("verdict") == Verdict.DEFERRED
            and result.get("cause") not in _GIVE_UP_CAUSES
        )
    match = _VERDICT_TOKEN.match(verdict)
    if not match or match.group(1) != Verdict.DEFERRED:
        return False
    text = log.read_text(errors="replace")
    notes = (_PROMOTE_TIMEOUT, _UNREADABLE_GATE, _STALE_GATE)
    return not any(note in text for note in notes)


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(
        prog="land_probe.py", description=(__doc__ or "").partition("\n")[0]
    )
    parser.add_argument("--describe", action="store_true")
    parser.add_argument("pr")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--log", default="")
    where.add_argument("--log-dir", default="")
    refuse_help_under_describe(parser, argv)
    ns = parser.parse_args(argv)
    try:
        log = find_log(ns.pr, ns.log, ns.log_dir)
    except NoLanding as exc:
        print(f"land_probe: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(describe(log)) if ns.describe else read(log).to_json())
    return 0


if __name__ == "__main__":
    sys.exit(main())
