"""Run a landing asked for on another host on `LANDING_HOST`, and copy its log back.

The landing turn, the slots, the PR locks and the line are files on `LANDING_HOST`, so every
landing runs there. `land.sh` on any other host starts the same `land.sh --detach` there over
one ssh command (`start`). It then copies that landing's log to its own output until the
landing ends, and exits with that landing's code (`RemoteLanding.copy`). No lock is held over
ssh.

The caller's log is a copy, so `cc-wait land <pr>`, a lander unit and a fan-out batch read the
same lines on either host. The landing records its verdict, its states and its annotation on
`LANDING_HOST`, and the copying process records none.

A copy that loses its ssh session connects again and goes on from the byte it reached. The
landing runs on whatever happens to the copy. The one exception is a stop: a SIGTERM or SIGINT
that reaches the copying process is passed on to the landing.

The settings a lander unit gives its landing go with it (`settings`). Their names go too, and
`options.parse_args` refuses a landing that names a setting it did not get, so the landing
policy never falls off on the way.

A `LANDING_HOST` that does not answer before the start leaves the landing to the caller's host,
which lands alone with the locks of that host. After the start it never does: a landing may be
running on `LANDING_HOST`, so the caller ends `handoff-timeout` instead.
"""

import contextlib
import inspect
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from deploy_tools.land_lib import detach, fresh, handoff
from deploy_tools.land_lib.lock_files import TURN_DIR_ENV, is_landing_host
from deploy_tools.land_lib.options import (
    ENV_KNOBS,
    HANDOFF_ENV,
    PRIMARY_ENV,
    SENT_KNOBS_ENV,
)
from deploy_tools.land_lib.outcome import Verdict, VerdictFile
from lib.detach_fork import rc_path
from lib.exit_codes import LAND_BAD_ARGS, LAND_FAILED, LAND_GAVE_UP
from lib.inventory_lists import LANDING_HOST
from lib.repo_paths import PRIMARY_CHECKOUT
from lib.ssh import KEEPALIVE, ssh_command

# Settings that name something of the caller's host.
_LOCAL_KNOBS = frozenset({PRIMARY_ENV, HANDOFF_ENV})
# Flags that name a file of the caller's host, each followed by its value.
_LOCAL_FLAGS = ("--log-dir", "--verdict-file")
_SSH_LOST = 255
# Seconds the signal of a stopped copy may take to reach the landing.
_SIGNAL_S = 15
_MARK = "land-follow:"
_REPORT = re.compile(rf"^{_MARK} (ended|died|gone)(?: (\d+))?$", re.MULTILINE)


@dataclass(frozen=True)
class LandingHost:
    """The host every landing runs on, and how long its callers wait for it.

    Attributes:
        checkout: the checkout there whose `land.sh` lands.
        probe_tries: how many times `answers` asks before it reads the host as down.
        retry_s: the pause between two tries to reach the host.
        give_up_s: how long a copy goes on trying after the host last answered. It fits in
            what `claude-land@.service`'s start timeout leaves past its landing's own budget
            (`hosts/tests/repo_crons/test_lander_deadlines_cover_the_soak.py`).
        stop_s: how long a stopped copy waits for the landing's last lines. With `_SIGNAL_S`
            it fits in the 90 seconds systemd gives a unit to stop.
    """

    name: str = LANDING_HOST
    checkout: Path = PRIMARY_CHECKOUT
    probe_tries: int = 3
    probe_s: float = 30
    start_s: float = 120
    retry_s: float = 10
    give_up_s: float = 900
    stop_s: float = 60

    def argv(self, command: str) -> list[str]:
        """The ssh command line that runs the shell command `command` on this host."""
        return [*ssh_command(), *KEEPALIVE, self.name, command]

    def run(
        self, command: str, timeout_s: float
    ) -> subprocess.CompletedProcess[str] | None:
        """Run `command` there; None when ssh failed or nothing came back in `timeout_s`."""
        try:
            done = subprocess.run(
                self.argv(command),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout_s,
                # A Ctrl-C reaches this process alone, which decides what it stops.
                start_new_session=True,
            )
        except OSError, subprocess.TimeoutExpired:
            return None
        return None if done.returncode == _SSH_LOST else done

    def open(self, command: str) -> subprocess.Popen[bytes] | None:
        """Start `command` there, its output on pipes; None when ssh did not start."""
        try:
            return subprocess.Popen(
                self.argv(command),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError:
            return None

    def answers(self) -> bool:
        """Whether this host runs a command, asked up to `probe_tries` times."""
        for attempt in range(self.probe_tries):
            if attempt:
                time.sleep(self.retry_s)
            done = self.run("true", self.probe_s)
            if done and done.returncode == 0:
                return True
        return False


@dataclass(frozen=True)
class Ended:
    """How a landing on `LANDING_HOST` ended, its lines already printed here.

    Attributes:
        rc: the exit code this process ends with.
        written: what `--verdict-file` records.
    """

    rc: int
    written: VerdictFile


def lands_there(hostname: str) -> bool:
    """Whether a landing asked for on `hostname` belongs on `LANDING_HOST` instead.

    A test's landing, whose locks `TURN_DIR_ENV` moved, stays where it is. So does a
    landing that a `land.sh` on this host started, because `LANDING_HOST` was down.
    """
    return not (
        is_landing_host(hostname)
        or os.environ.get(TURN_DIR_ENV)
        or os.environ.get(fresh.CHILD_ENV)
    )


def settings(environ: Mapping[str, str]) -> list[str]:
    """The `NAME=value` words that give a landing there the settings of `environ`.

    The last word names every setting sent, for `options.parse_args` to check.
    """
    names = [n for n in ENV_KNOBS if n not in _LOCAL_KNOBS and environ.get(n)]
    return [
        *(f"{name}={environ[name]}" for name in names),
        f"{SENT_KNOBS_ENV}={','.join(names)}",
    ]


def _argv_there(argv: list[str]) -> list[str]:
    """The caller's arguments without the ones about its own files, and with `--detach`."""
    out: list[str] = []
    words = iter(argv)
    for word in words:
        if word in _LOCAL_FLAGS:
            next(words, None)
        elif word != "--detach" and word.partition("=")[0] not in _LOCAL_FLAGS:
            out.append(word)
    return [*out, "--detach"]


def _end(pr: str, rc: int, why: str, verdict: Verdict | None = None) -> Ended:
    """End here, with the lines a landing that ended `rc` for `why` prints."""
    return Ended(*handoff.stopped(pr, rc, why, verdict))


def _written(text: str, rc: int) -> VerdictFile:
    """What `--verdict-file` records for a landing that printed `text` and ended `rc`."""
    result = detach.result_line_of(text) or ""
    line = detach.verdict_of(text)
    if line is None:
        why = detach.error_of(text) or "land: it reached no verdict"
        line = f"STOPPED: rc={rc} {' '.join(why.removeprefix('land: ').split())}"
    return VerdictFile(
        line, (detach.result_fields(text) or {}).get("cause", ""), result
    )


def start(there: LandingHost, pr: str, argv: list[str]) -> "RemoteLanding | Ended":
    """Start the landing `argv` asks for on `there`.

    A signal waits until `there` has answered, and then stops the landing that started.

    Returns:
        The landing, or how the request ended when `there` started none or did not say.
    """
    words = [
        "env",
        *settings(os.environ),
        "./scripts/deploy_tools/land.sh",
        *_argv_there(argv),
    ]
    done = signum = None
    try:
        with fresh.holds_off_signals():
            done = there.run(
                f"cd {shlex.quote(str(there.checkout))} && {shlex.join(words)}",
                there.start_s,
            )
    except fresh.Stopped as stop:
        signum = stop.signum
    started = detach.announced(done.stdout) if done and done.returncode == 0 else None
    if started:
        landing = RemoteLanding(there, pr, *started)
        return landing.stop(signum) if signum else landing
    if done is None or done.returncode == 0:
        return _end(
            pr,
            LAND_GAVE_UP,
            f"{there.name} was asked to land it and did not confirm; the landing may be "
            "running there, and a re-run of the same command names it or lands the PR",
            Verdict.HANDOFF_TIMEOUT,
        )
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    if detach.verdict_of(done.stdout) or done.returncode == LAND_BAD_ARGS:
        rc = done.returncode if done.returncode in handoff.LAND_CODES else LAND_FAILED
        return Ended(rc, _written(done.stdout + done.stderr, rc))
    why = " ".join(done.stderr.split())[-300:] or "no output"
    return _end(
        pr,
        LAND_FAILED,
        f"{there.name} started no landing (land.sh exit {done.returncode}: {why})",
    )


def _follow(log: str, offset: int, limit_s: float) -> str:
    """Copy `log` from byte `offset` to stdout until its landing ends; how it ended.

    It names nothing but `os`, `sys` and `time`, because `RemoteLanding` runs this source under
    `LANDING_HOST`'s own `python3`.

    Args:
        limit_s: The seconds after which the copy stops with its landing still running, or 0
            for none.

    Returns:
        `ended <code>` once the landing recorded its code, `died` when its process is gone and
        recorded none, `gone` when its log cannot be read, or "" at the limit.
    """
    stem = log.removesuffix(".log")
    began = time.monotonic()

    def read(path: str) -> str:
        try:
            with open(path) as file:
                return file.read().strip()
        except OSError:
            return ""

    while True:
        # Read in this order: a landing records its code after its last line, then exits.
        stat = read(f"/proc/{read(stem + '.pid') or 'none'}/stat")
        runs = bool(stat) and stat.rpartition(")")[2].split()[0] not in "ZX"
        code = read(stem + ".rc")
        try:
            with open(log, "rb") as file:
                file.seek(offset)
                text = file.read()
        except OSError:
            return "gone"
        sys.stdout.buffer.write(text)
        sys.stdout.buffer.flush()
        offset += len(text)
        if code:
            return f"ended {code}"
        if not runs:
            return "died"
        if limit_s and time.monotonic() - began >= limit_s:
            return ""
        time.sleep(1)


_SCRIPT = f"""import os, sys, time
{inspect.getsource(_follow)}
print({_MARK!r}, "following", file=sys.stderr, flush=True)
print({_MARK!r}, _follow(sys.argv[1], int(sys.argv[2]), float(sys.argv[3])), file=sys.stderr)
"""


class RemoteLanding:
    """A landing that runs on `there`, and the copy of its log this process prints."""

    def __init__(self, there: LandingHost, pr: str, pid: int, log: Path) -> None:
        self._there, self._pr, self._pid, self._log = there, pr, pid, log
        self._copied = b""

    def _where(self) -> str:
        return f"pid {self._pid} on {self._there.name}, log {self._log} there"

    def _session(self, limit_s: float = 0) -> tuple[bool, re.Match[str] | None]:
        """Copy the log over one ssh session.

        Only whole lines are printed and counted, so a session cut in the middle of a line
        leaves that line to the next session.

        Returns:
            Whether the session reached the landing's host, and the report the copy there
            ended with, or None for a session that was cut or reached `limit_s`.
        """
        command = shlex.join(
            [
                "python3",
                "-c",
                _SCRIPT,
                str(self._log),
                str(len(self._copied)),
                str(limit_s),
            ]
        )
        tail = b""
        proc = None
        try:
            with fresh.holds_off_signals():
                proc = self._there.open(command)
            if proc is None:
                return False, None
            assert proc.stdout and proc.stderr
            for line in proc.stdout:
                if line.endswith(b"\n"):
                    self._print(line)
                else:
                    tail = line
            said = proc.stderr.read().decode(errors="replace")
        finally:
            if proc:
                with proc:
                    proc.kill()
        report = _REPORT.search(said)
        if report and tail:
            self._print(tail + b"\n")
        return _MARK in said, report

    def _print(self, line: bytes) -> None:
        sys.stdout.write(line.decode(errors="replace"))
        sys.stdout.flush()
        # Last, so a signal here prints the line twice rather than never.
        self._copied += line

    def _ended(self, report: re.Match[str]) -> Ended:
        how, code = report.groups()
        if how == "ended" and code:
            rc = int(code)
            return Ended(rc, _written(self._copied.decode(errors="replace"), rc))
        lost = (
            "died before it recorded an exit code" if how == "died" else "lost its log"
        )
        return _end(
            self._pr, LAND_FAILED, f"the landing {lost} ({self._where()}); re-run it"
        )

    def copy(self) -> Ended:
        """Print the landing's log here until the landing ends, and return how it ended.

        A signal that stops this process is passed on to the landing first (`stop`).
        """
        there = self._there
        answered = time.monotonic()
        try:
            print(
                f"== landing PR #{self._pr} on {there.name}: {self._where()}",
                flush=True,
            )
            while True:
                reached, report = self._session()
                if report:
                    return self._ended(report)
                if reached:
                    answered = time.monotonic()
                    print(
                        f"land: the copy of the landing's log from {there.name} was cut; "
                        "connecting again",
                        file=sys.stderr,
                    )
                elif time.monotonic() - answered > there.give_up_s:
                    return _end(
                        self._pr,
                        LAND_GAVE_UP,
                        f"{there.name} did not answer for {there.give_up_s:g}s; the landing "
                        f"may still be running ({self._where()}), and a re-run of the same "
                        "command names it or lands the PR",
                        Verdict.HANDOFF_TIMEOUT,
                    )
                time.sleep(there.retry_s)
        except fresh.Stopped as stop:
            return self.stop(stop.signum)

    def stop(self, signum: int) -> Ended:
        """Pass `signum` to the landing, copy its last lines and return how it ended.

        A second signal changes nothing: `uv run` passes on the SIGTERM that systemd also
        sends to this process.
        """
        ended = None
        while ended is None:
            with contextlib.suppress(fresh.Stopped), fresh.holds_off_signals():
                ended = self._pass_on(signum)
        return ended

    def _pass_on(self, signum: int) -> Ended:
        there = self._there
        done = there.run(
            f"test -e {shlex.quote(str(rc_path(self._log)))} || kill -{signum} {self._pid}",
            _SIGNAL_S,
        )
        if done and done.returncode == 0:
            _, report = self._session(limit_s=there.stop_s)
            if report:
                return self._ended(report)
        why = f"the stop did not reach the landing in time; it may still be running ({self._where()})"
        print(f"land: {why}", file=sys.stderr)
        return Ended(128 + signum, VerdictFile(f"STOPPED: rc=1 PR #{self._pr} — {why}"))
