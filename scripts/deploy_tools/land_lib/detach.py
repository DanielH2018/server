"""`land.sh --detach`: fork the landing into a logged child, and record where to find it.

WHAT THIS REPLACES. A session had to write three things around every landing, by hand, in the
exact shape the `land-after-merge` skill spelled out: `git rev-parse origin/master` for
`--since`, a redirect to a logfile under `$CLAUDE_JOB_DIR/tmp`, and `timeout 1200 tail -f -n +1
<log> | grep -m1 '^VERDICT:'` to block on the result. This module does the first two. The wait
is `cc-wait land <pr>`, whose source is `land_probe.py`: one wait loop for every repo, defined in
the dotfiles `cc-wait` package rather than once per waiter.

THE REDIRECT IS THE POINT, NOT AN ASIDE. A backgrounded Bash call hands its child a
non-blocking stdout and stderr, and a Python write to a full non-blocking pipe raises
`BlockingIOError`. `land.py:main` clears O_NONBLOCK on its own fds, but the flag lives on the
open file description, so a handle that some other process also holds can have it set again. A
file opened here, by this process, cannot: that is why the whole fix has always been "redirect
to a file", and why doing it inside the script is safer than asking a caller to remember.

WHAT IS SHARED. The fork itself: `lib/detach_fork.py` owns the double fork and the move out of a
fan-out unit's cgroup. The rest stays here.

THE LANDING IS A GRANDCHILD, SO A KILL OF THE CALLER CANNOT REACH IT. A harness that
times out a Bash call kills the call's whole descendant tree, found by walking parent pids, not
just its process group. A child in its own session (`setsid`) is still a descendant, so a
landing killed that way dies partway through a fleet deploy with no verdict line.
So `fork` forks twice through `detach_fork.fork_detached`: the landing reparents to init or the
nearest subreaper, outside the caller's tree, and it holds no inherited descriptor beyond its log
and /dev/null.

THE LANDING LEAVES A FAN-OUT UNIT'S CGROUP. A fan-out agent runs in
`fanout-<n>.service`, and stopping that unit kills its whole cgroup, grandchildren included. The
landing moves itself into `land<pr>-<pid>.scope` before it starts anything, so stopping the batch
leaves its landing running to its verdict. The log's first line names the scope to stop instead.

THE LANDING'S EXIT CODE IS THE AUTHORITY, NEVER THE GREP. A grandchild cannot be reaped by the
waiter, so the landing records its own exit code in `<log stem>.rc` after flushing its last line.
`land_probe.py` reads that file first and the log second. A landing can exit with no `VERDICT:`
line at all (a stop that names no verdict leaves only its `land:` line, which `error_in` reads), and a
waiter that ended on the grep alone would either race the last flush or wait out its whole budget
on a run that had already finished. A landing that dies without writing the file -- SIGKILL, OOM
-- is reported as exactly that, through the pid `fork` records in `<log stem>.pid`. A SIGTERM or
SIGINT does not kill it outright: `until_stopped` unwinds the landing through its `finally`
blocks, so it still writes its annotation, prints a `land: stopped by <signal>` line and records
128 plus the signal's number.

THE LOG AND THE PID FILE EXIST BEFORE `land.sh --detach` RETURNS. The grandchild opens the log
itself, so without the parent's own `touch` a wait started straight after the return could find
no log, or an earlier landing's log for the same PR, and report that landing's verdict.
"""

import contextlib
import os
import pwd
import re
import shlex
import signal
import stat
import sys
import time
import traceback
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from deploy_tools.land_lib import fresh
from lib.detach_fork import (  # noqa: F401 -- the record readers are this module's API too
    START_GRACE_S,
    alive,
    close_inherited,
    fork_detached,
    leave_unit_cgroup,
    never_started,
    pid_path,
    rc_path,
    record_code,
    recorded_code,
    recorded_pid,
)

# Fallback /tmp dir is per user, suffixed with the user's name: a shared one created under the
# operator's 0007 umask shut the `claude` user out.
LOG_DIR_ENV = "CLAUDE_JOB_DIR"
FALLBACK_LOG_DIR = Path("/tmp/homelab-landings")
# Replaces the per-user fallback directory; the tests set it.
LOG_ROOT_ENV = "LAND_LOG_ROOT"

_VERDICT_LINE = re.compile(r"^VERDICT:.*$", re.MULTILINE)
_RESULT_LINE = re.compile(r"^LAND-RESULT: (.*)$", re.MULTILINE)
# `Landing.die` without a verdict (bad arguments, 64) writes only this stderr message.
_ERROR_LINE = re.compile(r"^land: ", re.MULTILINE)
# A line that cannot belong to a `land:` message: the next phase header or a verdict.
_NOT_A_CONTINUATION = re.compile(r"^(== |VERDICT:)", re.MULTILINE)


def log_path(pr: str, log_dir: Path | None = None) -> Path:
    """Create the log this landing writes, `<dir>/land<pr>-<UTC stamp>.log`, and return it.

    The PR number leads, because that is what a session looking for its own log greps for, and
    `fanout_lib/status.py` already globs `land*.log`. The stamp counts seconds. When another
    landing of the PR made its log in the same second, this one waits for the next, so no two
    landings write one file and the newest name is still the newest landing.

    Raises:
        UntrustedLogDir: as `default_log_dir` does, when `log_dir` is not given.
    """
    base = log_dir or default_log_dir()
    base.mkdir(parents=True, exist_ok=True)
    if not log_dir:
        # An absent directory passes the first check, so this one reads what the mkdir found.
        default_log_dir()
    while True:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        path = base / f"land{pr}-{stamp}.log"
        try:
            path.touch(exist_ok=False)
        except FileExistsError:
            time.sleep(0.1)
            continue
        return path


def default_log_dir() -> Path:
    """Where `land.sh --detach` writes when given no `--log-dir`. Creates nothing.

    Raises:
        UntrustedLogDir: the per-user directory is not a plain directory this user owns.
    """
    job_dir = os.environ.get(LOG_DIR_ENV)
    if job_dir:
        return Path(job_dir) / "tmp"
    return _owned_or_absent(user_log_dir())


def user_log_dir(user: str = "") -> Path:
    """The per-user landing directory of `user`, or of the caller. Reads nothing."""
    root = os.environ.get(LOG_ROOT_ENV)
    if root and not user:
        return Path(root)
    user = user or pwd.getpwuid(os.geteuid()).pw_name
    return FALLBACK_LOG_DIR.with_name(f"{FALLBACK_LOG_DIR.name}-{user}")


class UntrustedLogDir(Exception):
    """A landing-log directory exists and is not a plain directory this user owns."""


def _owned_or_absent(path: Path) -> Path:
    """`path`, once it is absent or a plain directory this user owns.

    Raises:
        UntrustedLogDir: the path exists and is a symlink, not a directory, or owned by
            another user.
    """
    try:
        found = path.lstat()
    except FileNotFoundError:
        return path
    except OSError as exc:
        raise UntrustedLogDir(f"{path} cannot be read: {exc.strerror}") from exc
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.geteuid():
        raise UntrustedLogDir(
            f"{path} is not a directory this user owns (a symlink, another type or another "
            "owner), so no landing log there is read or written; move it aside"
        )
    return path


def batch_log_path(worktree: str | Path, user: str = "") -> Path:
    """Where the landings of the fan-out batch in `worktree` write their logs. Reads nothing.

    The directory is `<checkout>-fanout-<batch>` under the per-user landing directory, outside
    the worktree, so `place clean` leaves the logs behind and the `/tmp` age rule removes them
    (`docs/claude/sessions/issue-claiming-and-fanout.md`, *A batch's landing log*). The
    checkout's directory name qualifies the batch, because a worktree is
    `<checkout>/.claude/worktrees/fanout-<batch>` and batch ids collide across repos. The batch
    has a directory of its own because its readers glob `land*.log` and mean the batch's
    landings alone. `$CLAUDE_JOB_DIR` is ignored: a reader on the dispatcher's side cannot
    know a batch session's job directory.

    This names the path for a command that runs on another host, or as `user` when the batch
    runs as another user. A reader on this host calls `batch_log_dir`.
    """
    path = Path(worktree)
    return user_log_dir(user) / f"{path.parent.parent.parent.name}-{path.name}"


def batch_log_dir(worktree: str | Path) -> Path:
    """`batch_log_path`, once it and the per-user directory above it are absent or this user's.

    The `VERDICT:` line in a log decides whether a batch finished, and the path is
    predictable in a shared `/tmp`, so a symlink or another user's directory there is
    refused rather than read.

    Raises:
        UntrustedLogDir: as `_owned_or_absent` does, for either directory.
    """
    path = batch_log_path(worktree)
    _owned_or_absent(path.parent)
    return _owned_or_absent(path)


def trusted_dir_test(path: Path) -> str:
    """The shell test `batch_log_dir` makes, for a command that runs on the batch's host."""
    return f"{owned_dir_test(path.parent)} && {owned_dir_test(path)}"


def owned_dir_test(path: Path) -> str:
    """The shell test that `path` is a plain directory the user running the command owns."""
    quoted = shlex.quote(str(path))
    return f"[ -d {quoted} ] && [ ! -L {quoted} ] && [ -O {quoted} ]"


def fresh_batch_log_dir_command(worktree: str | Path, user: str = "") -> str:
    """The shell that gives a new batch an empty, private log directory.

    `user` is as `batch_log_path` takes it.

    An existing directory is renamed to `<dir>.<UTC stamp>`, never deleted: it may hold the
    `merged after` line of a landed batch of the same name, and the `/tmp` age rule ages the
    renamed copy out as it does any other log. The command fails when the per-user directory
    above it is not that user's.
    """
    path = batch_log_path(worktree, user)
    quoted, base = shlex.quote(str(path)), shlex.quote(str(path.parent))
    return (
        f"mkdir -p -m 0700 {base} && {owned_dir_test(path.parent)} && "
        f"{{ ! {{ [ -e {quoted} ] || [ -L {quoted} ]; }} || "
        f'mv {quoted} {quoted}."$(date -u +%Y%m%dT%H%M%SZ)"; }} && '
        f"mkdir -m 0700 {quoted}"
    )


def verdict_in(log: Path) -> str | None:
    """The landing's `VERDICT:` line from `log`, or None when it has not written one."""
    try:
        return verdict_of(log.read_text(errors="replace"))
    except OSError:
        return None


def verdict_of(text: str) -> str | None:
    """The `VERDICT:` line in a landing log's `text`, or None without one."""
    match = _VERDICT_LINE.search(text)
    return match.group(0) if match else None


def result_in(log: Path) -> dict[str, str] | None:
    """The fields of the landing's `LAND-RESULT:` line in `log`, or None when it has none.

    A landing that stopped without naming a verdict has none, such as one a signal stopped.
    """
    try:
        return result_fields(log.read_text(errors="replace"))
    except OSError:
        return None


def result_fields(text: str) -> dict[str, str] | None:
    """The fields of the `LAND-RESULT:` line in a landing log's `text`, or None without one."""
    match = _RESULT_LINE.search(text)
    if not match:
        return None
    return dict(pair.split("=", 1) for pair in match.group(1).split() if "=" in pair)


def result_line_of(text: str) -> str | None:
    """The whole `LAND-RESULT:` line in a landing log's `text`, or None without one."""
    match = _RESULT_LINE.search(text)
    return match.group(0) if match else None


def error_in(log: Path) -> str | None:
    """The landing's last `land: <why>` stderr message from `log`, or None when it has none.

    A stop that names no verdict leaves this as the only reason in the log, so a waiter
    reports it rather than a bare "no VERDICT line". The last one is the stop: earlier
    `land:` lines are warnings the landing carried on past.

    The message runs to the next phase header or verdict line, else to the end of the log,
    because a refusal can span lines: `closing_refs.refuse_stray` lists the stray
    references and the remedy below its first line.
    """
    try:
        return error_of(log.read_text(errors="replace"))
    except OSError:
        return None


def error_of(text: str) -> str | None:
    """The last `land: <why>` message in a landing log's `text`, as `error_in` reads it."""
    starts = [m.start() for m in _ERROR_LINE.finditer(text)]
    if not starts:
        return None
    message = text[starts[-1] :]
    end = _NOT_A_CONTINUATION.search(message)
    return (message[: end.start()] if end else message).rstrip()


def fork(
    log: Path,
    landing: Callable[[], int],
    scope_prefix: str = "land",
    spawn: Callable[[Callable[[], None]], int] = fork_detached,
    keep: Iterable[int] = (),
) -> int:
    """Run `landing` in a detached, logged grandchild; its pid, in the parent.

    The grandchild is in its own session, outside the caller's process tree, and out of any
    fan-out unit's cgroup. It gets stdin on /dev/null, stdout/stderr on `log` and no other
    inherited descriptor but `keep`. It runs `landing`, writes the exit code to `rc_path(log)`, and leaves
    through `os._exit` so none of the parent's frames unwind twice. The parent creates `log`
    first and records the pid in `pid_path(log)` before it returns, so a wait started straight
    after the return finds this landing and no earlier one.

    Args:
      log: the file the landing's stdout and stderr are rebound to. Opened here, by this
        process, which is what guarantees the blocking handle Ansible needs.
      landing: what the grandchild runs; its return value is the recorded exit code.
      scope_prefix: the name of the transient scope the landing moves into, before its pid.
      spawn: starts the detached body and returns its pid; a test passes one that delays it.
      keep: descriptors the landing inherits, such as the PR lock's (`pr_lock.Held.keep`).

    Returns:
      The landing's pid. Only the parent ever returns from this function.
    """
    log.touch()
    sys.stdout.flush()
    sys.stderr.flush()
    pid = spawn(lambda: _run_landing(log, landing, scope_prefix, keep))
    pid_path(log).write_text(f"{pid}\n")
    return pid


def _run_landing(
    log: Path,
    landing: Callable[[], int],
    scope_prefix: str,
    keep: Iterable[int],
) -> None:
    """The grandchild's body: rebind stdio, drop inherited fds, leave the unit, run, record."""
    code = 1
    try:
        null = os.open(os.devnull, os.O_RDONLY)
        out = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(null, 0)
        os.dup2(out, 1)
        os.dup2(out, 2)
        close_inherited(keep)
        # Before `landing` starts anything: a child started while the move is pending stays in the
        # unit's cgroup.
        moved = leave_unit_cgroup(scope_prefix)
        if moved:
            print(moved, flush=True)
        code = until_stopped(landing)
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    except Exception:
        traceback.print_exc()
    finally:
        code = code if isinstance(code, int) else 1
        with contextlib.suppress(Exception):
            sys.stdout.flush()
            sys.stderr.flush()
        # After the flush, so a reader that sees the code also sees the last log line.
        record_code(log, code)
        os._exit(code)


def until_stopped(landing: Callable[[], int]) -> int:
    """`landing()`'s exit code, or 128 plus the signal's number when SIGTERM or SIGINT stops it.

    The signal unwinds the landing through its `finally` blocks, so it still writes its
    annotation, and the `land:` line printed here is the reason `error_in` reports.
    """
    try:
        with fresh.dies_on_a_signal():
            return landing()
    except fresh.Stopped as stop:
        name = signal.Signals(stop.signum).name
        print(f"land: stopped by {name} before it reached a verdict", file=sys.stderr)
        return 128 + stop.signum


def wait_command(pr: str, log: Path) -> str:
    """The `cc-wait` command that waits on this landing, and resumes the wait when re-run."""
    return f"cc-wait land {pr} --log {log}"


_ANNOUNCED = re.compile(
    r"^land --detach: running in background \(pid (\d+)\)\.\n  log:  (.+)$",
    re.MULTILINE,
)


def announced(text: str) -> tuple[int, Path] | None:
    """The pid and the log `announce` printed into `text`, or None when it printed neither."""
    match = _ANNOUNCED.search(text)
    return (int(match.group(1)), Path(match.group(2))) if match else None


def announce(pid: int, log: Path, pr: str, out: TextIO | None = None) -> None:
    """Tell the caller where the landing is and the one command that waits on it."""
    stream = out if out is not None else sys.stdout
    print(f"land --detach: running in background (pid {pid}).", file=stream)
    print(f"  log:  {log}", file=stream)
    print(f"  wait: {wait_command(pr, log)}", file=stream)
    stream.flush()
