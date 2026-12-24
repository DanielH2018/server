"""Page the operator when a fan-out batch's unit stops without finishing.

`launch.systemd_run_command` runs this as the unit's `ExecStopPost=`, with the batch's
worktree as its cwd. It classifies the batch exactly as `fanout.py place status` would, from
the same files and from the stop result systemd hands an `ExecStopPost=` in its environment,
then starts `fanout-alert@<unit>:<state>.service`. That system unit holds the Discord webhook,
which this user never reads; polkit (`50-claude-fanout-alert.rules`) lets the user start it
for a fixed set of states and nothing else.

`status` and `cc-wait fanout` read a blocked batch only while an orchestrator session is alive to
ask, and the orchestrator dies with its session.

A `needs-input` batch with an open PR is the one that waits. Its orchestrator finishes most of
them within 3 hours, so `FanoutBatchNeedsInput` pages for one once it has stood for 3
hours. That rule reads the gauge each server-lander pass writes, so the page waits only for a
batch the gauge counts (`gauge_counts`). Every other batch pages at once.

Usage::

    notify.py --batch 4602 --unit fanout-4602 --branch worktree-fanout-4602 \
        --repo DanielH2018/server
"""

import os
import shlex
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import sys as _sys


from deploy_tools.land_lib.detach import UntrustedLogDir, batch_log_dir
from dev.fanout_lib.brief import _snapshot_root, _worktree_path
from dev.fanout_lib import operator_waits
from dev.fanout_lib.branch_pr import BranchPrs
from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.record_store import STATE_DIR, saved_records
from dev.fanout_lib.target import HEADLESS_PYTHON, SERVER, Target, branch_name
from dev.fanout_lib.batch_state import RAN_NOTHING, BatchState
from dev.fanout_lib.status import (
    VERDICT,
    BatchStatus,
    parse_status,
    reconciled,
)
from dev.fanout_lib.transport import branch_pr_urls, merged_pr_url, this_host
from lib.cli_help import ArgumentParser
from lib.exit_codes import OK
from lib.worktree_owner import branch_prefix

# `done`, `landed` and `parked` do not page: the sub-coordinator that owns a parked batch re-lands
# it once the hold clears.
PAGED_STATES = (
    BatchState.FAILED,
    BatchState.NEEDS_INPUT,
    BatchState.NO_PR,
    BatchState.NO_VERDICT,
    BatchState.NO_REPORT,
)
NO_COORDINATOR = "no-coordinator"
# Every state the polkit rule admits; a test holds the two equal.
ALERT_STATES = (*PAGED_STATES, NO_COORDINATOR)
ALERT_UNIT = "fanout-alert@{unit}:{state}.service"
START_TIMEOUT_S = 30.0
# The Prometheus rule that pages a `needs-input` batch `gauge_counts`, 3 hours after it stopped.
DELAYED_ALERT = "FanoutBatchNeedsInput"
# A run that ran a phase saves its record as its last act, so an older one is an earlier run's.
RECORD_FRESH_S = 600
# This file, relative to a checkout, as `launch.REVIEW_SCRIPT` is.
NOTIFY_SCRIPT = "scripts/dev/fanout_lib/notify.py"


# DECIDED: the notifier runs from the batch's own worktree, and does not run when that tree
# is gone. A batch whose tree vanished before its unit stopped was removed by the agent's own
# tidy-up or by `clean` after its PR landed, which `status` reads as `no-report` and almost
# always reconciles to `landed`. The `-` prefix makes the failed chdir harmless, and running
# the host's primary checkout instead would run a copy that can lag `origin/master`.
# Its output goes to `.fanout/notify.log`, because systemd opens the unit's `file:` outputs
# without truncating them: a line on stdout would overwrite the head of `report.json`.
# Both behaviours were measured with transient user units on systemd 255.
def stop_post(batch: str, target: Target) -> str:
    """The quoted `ExecStopPost=` property `launch.systemd_run_command` gives a batch's unit.

    Another repo's worktree does not carry this file, so its batch runs the copy in its
    snapshot of this repo, as `launch.review_script` does.
    """
    script, copy = NOTIFY_SCRIPT, _worktree_path(batch, target)
    if not target.is_server:
        copy = _snapshot_root(batch, target)
        script = f"{copy}/{NOTIFY_SCRIPT}"
    command = (
        f"exec env PYTHONPATH={copy}/scripts "
        f"uv run --no-project --no-python-downloads --python {HEADLESS_PYTHON} "
        f"{script} --batch {batch} --unit {target.unit_prefix}-{batch} "
        f"--branch {branch_name(batch)} --repo {target.repo} >>.fanout/notify.log 2>&1"
    )
    return shlex.quote(f'ExecStopPost=-/bin/sh -c "{command}"')


def _tail(path: Path, size: int = 2000) -> str:
    try:
        return path.read_bytes()[-size:].decode(errors="replace")
    except OSError:
        return ""


def _last_verdict(fanout: Path) -> str:
    try:
        logs = batch_log_dir(fanout.parent)
    except UntrustedLogDir:
        return ""
    lines = [
        line
        for log in sorted(logs.glob("land*.log"))
        for line in _tail(log, 1 << 20).splitlines()
        if VERDICT.match(line)
    ]
    return lines[-1] if lines else ""


def status_block(batch: str, env: Mapping[str, str], fanout: Path) -> str:
    """The text `status_command` would print for this batch, read on the stopping unit.

    A `systemctl show` of the unit during its own `ExecStopPost=` reads `deactivating` with a
    `Result` not yet final, so the result comes from what systemd sets for this command:
    `SERVICE_RESULT`, and `EXIT_STATUS`, a number, or a signal name when the process was
    killed.
    """
    return (
        f"=== {batch}\n"
        "ActiveState=deactivating\n"
        f"Result={env.get('SERVICE_RESULT', '')}\n"
        f"ExecMainStatus={env.get('EXIT_STATUS', '')}\n"
        f"--- stderr\n{_tail(fanout / 'stderr.log')}\n"
        f"--- report\n{_tail(fanout / 'report.json', 1 << 22)}\n"
        f"--- verdict\n{_last_verdict(fanout)}\n"
    )


# `claude` traps SIGTERM and exits 143; a review unit's Python dies by the signal.
_TERM_EXITS = frozenset({("exited", "143"), ("killed", "TERM")})


def stopped_on_request(env: Mapping[str, str]) -> bool:
    """Whether a stop job ended the unit, as `fanout.py place stop` and `abandon` run.

    Whoever ran the stop already knows about it, so it does not page. A `RuntimeMaxSec=`
    expiry sends the same SIGTERM but records `SERVICE_RESULT=timeout`, so it still pages,
    and so does an OOM kill, which is a SIGKILL. Both were measured on systemd 255.
    """
    exit_ = (env.get("EXIT_CODE", ""), env.get("EXIT_STATUS", ""))
    return env.get("SERVICE_RESULT") != "timeout" and exit_ in _TERM_EXITS


def classify(
    b: Batch,
    env: Mapping[str, str],
    fanout: Path,
    merged_pr: Callable[[str, str], str] = merged_pr_url,
) -> BatchStatus:
    """`b`'s state as `status` reads it, a `no-report` reconciled against a merged PR."""
    (s,) = parse_status([b], status_block(b.batch, env, fanout))
    return reconciled(s, b.branch, merged_pr, b.repo)


def gauge_counts(
    b: Batch,
    branch_prs: Callable[[str, str], BranchPrs | None] = branch_pr_urls,
    state_dir: Path = STATE_DIR,
    clock: Callable[[], float] = time.time,
) -> bool:
    """Whether the server lander's `needs-input` gauge carries the age of this stopped batch.

    The gauge reads the operator user's review records and the open PRs. So it misses a batch of
    another repo, an agent user's batch, a `--no-review` batch, and a batch whose PR is not
    open. A batch that waits for an operator ruling is counted, but it is the operator's at
    once, so it reads as False too. So does a PR list GitHub did not return.
    """
    if b.repo != SERVER or branch_prefix(b.branch):
        return False
    name, record = next(saved_records(state_dir, b.batch), ("", {}))
    saved = operator_waits.saved_at({"file": name})
    if saved is None or clock() - saved > RECORD_FRESH_S:
        return False
    if record.get("outcome") != BatchState.NEEDS_INPUT:
        return False
    if operator_waits.reason_of(str(record.get("land_hold") or "")) == "operator-step":
        return False
    prs = branch_prs(b.branch, b.repo)
    return prs is not None and record.get("pr") in prs.open


def alert_unit(unit: str, state: str) -> str:
    return ALERT_UNIT.format(unit=unit, state=state)


def page_command(unit: str, state: str) -> list[str]:
    """Start the alert without waiting on it: its delivery retries for as long as it takes."""
    return [
        "systemctl",
        "start",
        "--no-block",
        "--no-ask-password",
        alert_unit(unit, state),
    ]


def notify(
    b: Batch,
    env: Mapping[str, str],
    fanout: Path,
    merged_pr: Callable[[str, str], str] = merged_pr_url,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    delayed: Callable[[Batch], bool] = gauge_counts,
) -> str:
    """Page for `b` when its unit stopped on a paged state; return the line to log.

    A `needs-input` batch that `delayed` accepts is left to `DELAYED_ALERT`. A resume that
    ran nothing pages for nobody, because the run that held its PR already did.
    """
    if stopped_on_request(env):
        return f"{b.unit}: stopped on request, no page"
    state = classify(b, env, fanout, merged_pr).state
    if state not in PAGED_STATES:
        return f"{b.unit}: {state}, no page"
    report = _tail(fanout / "report.json", 1 << 22)
    if state == BatchState.NEEDS_INPUT and f'"{RAN_NOTHING}": true' in report:
        return f"{b.unit}: {state}, a resume that ran nothing, no page"
    if state == BatchState.NEEDS_INPUT and delayed(b):
        return f"{b.unit}: {state}, no page now, {DELAYED_ALERT} pages after 3 hours"
    proc = run(
        page_command(b.unit, state),
        capture_output=True,
        text=True,
        timeout=START_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0:
        return f"{b.unit}: {state}, page FAILED to start: {proc.stderr.strip()}"
    return f"{b.unit}: {state}, paged through {alert_unit(b.unit, state)}"


def main(argv: list[str] | None = None) -> int:
    p = ArgumentParser(
        prog="notify.py",
        description=(__doc__ or "").partition("\n")[0],
        allow_abbrev=False,
    )
    p.add_argument("--batch", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--repo", required=True)
    args = p.parse_args(argv)
    b = Batch(
        args.batch,
        this_host(),
        str(Path.cwd()),
        args.branch,
        args.unit,
        [],
        "",
        repo=args.repo,
    )
    print(notify(b, os.environ, Path.cwd() / ".fanout"), flush=True)
    return OK


if __name__ == "__main__":
    _sys.exit(main())
