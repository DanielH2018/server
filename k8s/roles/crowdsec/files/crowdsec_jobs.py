#!/usr/bin/env python3
"""Run crowdsec's maintenance jobs on their schedules, inside the crowdsec pod.

The `crowdsec-jobs` sidecar of the crowdsec Deployment runs this module as its only process.
Each job needs `cscli` against the LAPI's own database, and only a container in the LAPI's pod
can run that without a `pods/exec` grant. So the jobs run here, beside the engine, rather than
as CronJobs or as daniel-box root crons.

Four jobs run, each on its UTC schedule:

    crowdsec-remote-allowlist  remote_allowlist.py  every 5 minutes  exports its verdict
    crowdsec-appsec-verify     appsec_verify.py     every 15 minutes exports its verdict
    crowdsec-bouncer-prune     bouncer_prune.py     at minute 17     logs only
    crowdsec-home-allowlist    home_allowlist.py    every 5 minutes, exports its verdict
                                                    one minute after the crowdsec-home-ips CronJob

Each job but the prune exports its verdict as gauges on `/metrics`, on the port in
`JOBS_METRICS_PORT`, which the `pod-producers` rules read. The exporter is
`scripts/lib/check_exporter.py`, which the pod mounts at `lib/check_exporter.py`.

Each run is a child `python3` process, so a job that crashes or hangs cannot stop this one. A
run that outlives its timeout is killed and counts as failed. A job that fails is run once more
after RECHECK_S, and only a second failure is reported as down. A job still running when its next
slot comes is skipped for that slot, as `concurrencyPolicy: Forbid` would skip it. This process
takes the child's exit code and last output line as the verdict, prints
`<tag>: status=<up|down> <summary>` to stdout, and records the verdict for `/metrics`. Each
stdout line carries a syslog-style prefix, `<UTC time> <pod name> <tag>: <message>`, and is
flushed as it is written.

No job runs in the first `STARTUP_GRACE_S` seconds. The engine container writes
`/etc/crowdsec` on start, and a job that ran before it finished would page a fault that does
not exist.

Usage:

    python3 /jobs/crowdsec_jobs.py               # the sidecar's command; runs until SIGTERM
    python3 /jobs/crowdsec_jobs.py --run <tag>   # one job now, run again if it fails, then exit

`--run` exits with the job's own exit code and prints as a scheduled run does. `-h` and
`--help` print this text and exit 0.
"""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn, Protocol

from lib import check_exporter

JOBS_DIR = Path(__file__).resolve().parent
STARTUP_GRACE_S = 120
# How long a failed job waits before its second run, long enough for a restarting API to answer.
RECHECK_S = 30


class Running(Protocol):
    """A started run, as `tick` reads it: only whether it is still going."""

    def is_alive(self) -> bool: ...


@dataclass(frozen=True)
class Job:
    """One scheduled job.

    Attributes:
        tag: the name its log lines start with, which was its syslog tag on the host.
        script: the module under JOBS_DIR that the run starts.
        period: minutes between runs.
        offset: the minute of each period the run starts at.
        timeout_s: how long one run may take before it is killed. Each is below its period. A
            job that hangs twice takes its next slot too, and still reports inside the
            exporter's deadline of `check_exporter.DEADLINE_PERIODS` periods.
        exports: whether the job's verdict is served on `/metrics`.
    """

    tag: str
    script: str
    period: int
    offset: int
    timeout_s: int
    exports: bool


JOBS = (
    Job(
        "crowdsec-remote-allowlist",
        "remote_allowlist.py",
        period=5,
        offset=0,
        timeout_s=180,
        exports=True,
    ),
    Job(
        "crowdsec-appsec-verify",
        "appsec_verify.py",
        period=15,
        offset=0,
        timeout_s=300,
        exports=True,
    ),
    # No verdict export: a failed run only lets bouncer rows accumulate; its log line is the
    # evidence.
    Job(
        "crowdsec-bouncer-prune",
        "bouncer_prune.py",
        period=60,
        offset=17,
        timeout_s=600,
        exports=False,
    ),
    # One minute after each crowdsec-home-ips slot, so each run reads that slot's lookup.
    Job(
        "crowdsec-home-allowlist",
        "home_allowlist.py",
        period=5,
        offset=1,
        timeout_s=180,
        exports=True,
    ),
)

EXPOSITION = check_exporter.Exposition(
    {
        job.tag: job.period * 60 * check_exporter.DEADLINE_PERIODS
        for job in JOBS
        if job.exports
    }
)


def entrypoint(main: Callable[[], int], doc: str | None) -> NoReturn:
    """Runs a job script's `main` as its `__main__` block, and exits with its code.

    `-h` or `--help` prints `doc` and exits 0. A `subprocess.CalledProcessError` from `main`
    prints one line to stderr, `<verb> failed rc=<code>: <last output line>`, and exits 1, so
    `run_job` takes that line as the run's summary. The verb is the binary's name and the first
    two words after it that are not flags. It never names a later word, because the line reaches
    the pod log and Loki, and an allowlist call's later word is a client address.
    """
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((doc or "").strip())
        sys.exit(0)
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        tail = (exc.stderr or exc.stdout or "").strip().splitlines()
        words = [Path(exc.cmd[0]).name, *exc.cmd[1:]]
        verb = " ".join([w for w in words if not w.startswith("-")][:3])
        print(
            f"{verb} failed rc={exc.returncode}: {tail[-1] if tail else 'no output'}",
            file=sys.stderr,
        )
        sys.exit(1)


def emit(
    line: str,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    host: Callable[[], str] = socket.gethostname,
    write: Callable[..., None] = print,
) -> None:
    """Prints one `<tag>: <message>` line to stdout in the host crons' syslog shape.

    The prefix is the two whitespace-free tokens rsyslog writes, an ISO time and the host, here
    the pod name: the readers of this stream match exactly two tokens before the tag. The flush
    is per line, because a pipe is block-buffered, and an OOM kill would discard a buffered
    verdict before the container log ever held it.
    """
    stamp = now().strftime("%Y-%m-%dT%H:%M:%SZ")
    write(f"{stamp} {host()} {line}", flush=True)


def due(job: Job, minute: int) -> bool:
    """Whether `job` starts at `minute` of the UTC hour."""
    return minute % job.period == job.offset


def outcome(job: Job, returncode: int, output: str) -> tuple[str, str]:
    """`(status, summary)` from one run: `up` on exit 0, and the last line of its output."""
    lines = [line for line in output.splitlines() if line.strip()]
    summary = lines[-1] if lines else f"{job.script} exited {returncode} with no output"
    return ("up" if returncode == 0 else "down"), summary


def run_job(
    job: Job,
    *,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    out: Callable[[str], None] = emit,
    export: Callable[[str, bool, float], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Runs `job`, prints its verdict and records it for `/metrics`.

    A run that fails is started once more after RECHECK_S, and only the second run is the
    verdict, so one failed `kubectl` or `cscli` call exports nothing. Every job only converges a
    list or reads one, so a second run is safe.

    `export` is `Exposition.record`'s signature. Only a job that exports records, and
    only the scheduler passes it: a `--run` is a second process that serves nothing.

    Returns:
        The last run's exit code, 1 for a run killed at its timeout.
    """
    returncode, status, summary = _run_once(job, runner, out)
    if returncode != 0:
        out(f"{job.tag}: running again in {RECHECK_S}s, first run: {summary}")
        sleep(RECHECK_S)
        returncode, status, summary = _run_once(job, runner, out)
    out(f"{job.tag}: status={status} {summary}")
    if job.exports and export is not None:
        export(job.tag, returncode == 0, time.time())
    return returncode


def _run_once(
    job: Job,
    runner: Callable[..., subprocess.CompletedProcess],
    out: Callable[[str], None],
) -> tuple[int, str, str]:
    """One child run: its exit code, then `outcome`'s status and summary."""
    try:
        done = runner(
            [sys.executable, str(JOBS_DIR / job.script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=job.timeout_s,
        )
        returncode, output = done.returncode, done.stdout or ""
    except subprocess.TimeoutExpired:
        returncode, output = (
            1,
            f"{job.script} killed after its {job.timeout_s}s timeout",
        )
    status, summary = outcome(job, returncode, output)
    if returncode != 0:
        # The summary is the last line; the lines above are the failure's evidence and a pod log is
        # the only place they survive.
        for line in output.splitlines()[:-1]:
            out(f"{job.tag}: {line}")
    return returncode, status, summary


def start_thread(job: Job) -> threading.Thread:
    thread = threading.Thread(
        target=run_job,
        args=(job,),
        kwargs={"export": EXPOSITION.record},
        name=job.tag,
        daemon=True,
    )
    thread.start()
    return thread


def tick(
    minute: int,
    running: dict[str, Running],
    *,
    start: Callable[[Job], Running] = start_thread,
    out: Callable[[str], None] = emit,
) -> None:
    """Starts every job due at `minute` whose previous run has finished."""
    for job in JOBS:
        if not due(job, minute):
            continue
        previous = running.get(job.tag)
        if previous is not None and previous.is_alive():
            out(
                f"{job.tag}: skipped minute {minute:02d}, the previous run is still going"
            )
            continue
        running[job.tag] = start(job)


def main(
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    start: Callable[[Job], Running] = start_thread,
    minutes: int | None = None,
    grace_s: float = STARTUP_GRACE_S,
) -> int:
    """Runs the schedule until SIGTERM, or for `minutes` minute boundaries when a test sets it.

    A wake before the boundary sleeps again. The minute passed to `tick` is the boundary it slept
    to, not the clock read after waking, so a wake that runs late, past the next boundary, still
    starts the jobs of the minute it waited for. The minutes it overslept are not made up.
    """
    started = clock()
    running: dict[str, Running] = {}
    while minutes is None or minutes > 0:
        boundary = (int(clock() // 60) + 1) * 60
        while (now := clock()) < boundary:
            sleep(boundary - now)
        if boundary - started >= grace_s:
            tick(boundary // 60 % 60, running, start=start)
        if minutes is not None:
            minutes -= 1
    return 0


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    if sys.argv[1:2] == ["--run"]:
        by_tag = {job.tag: job for job in JOBS}
        if sys.argv[2:3] == [] or sys.argv[2] not in by_tag:
            print(f"--run takes one of: {', '.join(by_tag)}", file=sys.stderr)
            sys.exit(2)
        sys.exit(run_job(by_tag[sys.argv[2]]))
    # PID 1 ignores a signal with no handler, so without this the kubelet waits out the grace period
    # on every restart.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if os.environ.get("JOBS_METRICS_PORT"):
        EXPOSITION.serve(int(os.environ["JOBS_METRICS_PORT"]))
    sys.exit(main())
