"""`land.sh --fresh`: land from a detached checkout of origin/master made for this run.

A checkout the caller makes by hand goes stale again as soon as master moves, and the
`git -C <primary> worktree add` it took is a command a worktree-isolated session's guard
refuses. `--fresh` makes that checkout inside the landing, from the primary so it shares the
primary's refs, runs the `land.sh` in it with the same arguments minus `--fresh`, and removes
it afterwards.

A landing whose own code lags master reaches the same checkout without the flag. Before the
merge, `classify.refuse_stale_code_before_merge` raises `LandFresh`, and land.py re-runs the
whole landing there. After the merge, `classify.refuse_stale_code` raises `GradeFresh`, and
land.py runs the merged PR's grading there.

The landing `land_fresh` runs reads `CHILD_ENV` and never re-runs itself that way, so a master
that moves again ends that landing `refused` and no landing re-runs twice.

A landing that holds the landing turn with landing code older than master's hands the turn to
the same kind of checkout (`turn.HandOver`), so the turn's holder forms its batch with
master's code. The child inherits the turn's locked descriptor, named in `TURN_FD_ENV`.

The child landing is for the parent's own PR, so it takes no PR lock of its own. A parent that
holds the PR lock over ssh passes the session's stdin pipe, named in `PR_LOCK_FD_ENV`, so the
child reads whether that session ended before its merge (`pr_lock.keep`). A detached parent
also passes its log, named in `PR_LOCK_LOG_ENV`, so the record the child writes when it takes
the lock back names the log its output goes to.

Only the child writes the landing's ledger line, so it starts its ledger from its parent's,
passed in `LEDGER_ENV`. Its line adds the parent's elapsed seconds to `wait_merge` and `total`,
and its `turn_wait`, `serial_wait`, `yield_wait`, `batch`, `batched` and `drain_wait` start at
the parent's. A PR the parent saw merged starts the child's `t_merged`, so a child stopped
before its own first read of the PR still records that the PR merged. Its `t_start` stays its
own, so its merge budgets and `LAND_DEADLINE` cap count from the checkout.

The checkout's `land.sh` is a child process, not an exec, so this process outlives it and the
`finally` removes the checkout whatever the child's exit code. Under `--detach`, land.py forks
first and runs this inside the fork, so the checkout lives until the landing ends.

The checkout lives under `checkouts_root()`, on disk: `/tmp` on daniel-box is a tmpfs, where
each 353 MB checkout held RAM. SIGTERM unwinds through the `finally` too. This process first
passes the signal to the child landing and waits for it to end, so the child neither keeps the
landing turn nor runs on in a removed checkout. A landing killed outright leaves its checkout
behind, so each checkout carries an `flock` that this process and the child landing hold, and
every fresh landing first removes the checkouts no process holds.
"""

import contextlib
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Never, Protocol

from deploy_tools.land_lib.options import Options
from lib.git import git as _git

if TYPE_CHECKING:
    from deploy_tools.land_lib.ledger import Ledger

FRESH_FLAG = "--fresh"
BASE = "origin/master"
LAND_SH = "scripts/deploy_tools/land.sh"
# The landing turn's locked descriptor, which a child landing inherits (`turn._adopt`).
TURN_FD_ENV = "LAND_TURN_FD"
# The ssh session pipe that holds the parent's PR lock, which a child landing adopts
# (`pr_lock.take`).
PR_LOCK_FD_ENV = "LAND_PR_LOCK_FD"
# The detached parent's log, which a child landing names when it takes the PR lock back.
PR_LOCK_LOG_ENV = "LAND_PR_LOCK_LOG"
# The parent landing's elapsed seconds, waits and merge, which the child's ledger starts from.
LEDGER_ENV = "LAND_PARENT_LEDGER"
# Set for the landing `land_fresh` runs, which refuses where its parent re-ran.
CHILD_ENV = "LAND_FRESH_CHILD"
# Each git step is a fetch or a local worktree change; ten minutes bounds a hung remote.
GIT_TIMEOUT_S = 600
# How long a stopped landing waits for its child to record its stop before killing it.
STOP_WAIT_S = 60
CHECKOUT_PREFIX = "land-fresh-"


# Where a landing's worktrees go: on disk, because `/tmp` on daniel-box is a tmpfs.
LANDING_CACHE = "~/.cache/homelab"


def checkouts_root() -> Path:
    """The directory the fresh checkouts go in, under the landing user's `LANDING_CACHE`."""
    return Path(LANDING_CACHE).expanduser() / "land-fresh"


def child_argv(argv: list[str], since: str) -> list[str]:
    """`argv` for the checkout's `land.sh`: without `--fresh` and `--detach`, with `--since`.

    `--detach` is dropped because the caller has already forked when it asked for it. `since`
    is added when the caller resolved it and `argv` names none, so the child keeps the
    pre-merge tip a detached landing reads before it arms.
    """
    out = [a for a in argv if a not in (FRESH_FLAG, "--detach")]
    if since and not any(a == "--since" or a.startswith("--since=") for a in out):
        out += ["--since", since]
    return out


class PrLock(Protocol):
    """The parent's PR lock as a child landing inherits it: `pr_lock.Held`, which imports this."""

    @property
    def session(self) -> int | None: ...

    @property
    def log(self) -> Path | None: ...


class GradeFresh(Exception):
    """A merged PR whose grading moves to a fresh checkout, because this one lags master.

    Attributes:
      argv: the arguments for the fresh checkout's `land.sh`.
    """

    def __init__(self, argv: list[str], why: str) -> None:
        super().__init__(why)
        self.argv = argv


class LandFresh(Exception):
    """An unmerged PR whose landing re-runs from a fresh checkout, because this one lags master."""


class CheckoutFailed(Exception):
    """The fresh checkout's `land.sh` never started: the checkout or the exec failed."""


class Stopped(KeyboardInterrupt):
    """A SIGTERM or SIGINT that `dies_on_a_signal` turned into an unwind.

    Attributes:
      signum: the signal's number.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(f"signal {signum}")
        self.signum = signum


def parent_ledger(ledger: "Ledger", now: float) -> str:
    """`LEDGER_ENV`'s value for a child of the landing `ledger` records, at clock time `now`.

    One `name=<int>` field per value, space-separated; a value the ledger never recorded is left
    out. `merged` is the seconds since the merge.
    """
    fields = {
        "elapsed": int(now - ledger.t_start) + ledger.inherited_s,
        "merged": None if ledger.t_merged is None else int(now - ledger.t_merged),
        "turn_wait": ledger.turn_wait,
        "serial_wait": ledger.serial_wait,
        "yield_wait": ledger.yield_wait,
        "batch": ledger.batch,
        "batched": ledger.batched,
        "drain_wait": ledger.drain_wait,
    }
    return " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)


def inherit_ledger(ledger: "Ledger") -> None:
    """Start `ledger` from the parent's that `LEDGER_ENV` carries.

    Sets `continues`, `inherited_s` to the parent's elapsed seconds, `t_merged` to when the
    parent saw the PR merged, and each wait the parent passed, and leaves `t_start` alone. A
    field that is not a whole number is skipped, and `ledger` is left alone when no parent
    passed one. Removes the variable, so no landing this one starts counts
    them again.
    """
    raw = os.environ.pop(LEDGER_ENV, "")
    values = {
        name: int(value)
        for name, _, value in (field.partition("=") for field in raw.split())
        if value.isdigit()
    }
    ledger.continues = bool(raw)
    ledger.inherited_s = values.get("elapsed", ledger.inherited_s)
    if "merged" in values:
        ledger.t_merged = ledger.t_start - values["merged"]
    if "turn_wait" in values:
        ledger.turn_wait = values["turn_wait"]
    ledger.serial_wait = values.get("serial_wait", ledger.serial_wait)
    ledger.yield_wait = values.get("yield_wait", ledger.yield_wait)
    ledger.batch = values.get("batch", ledger.batch)
    ledger.batched = values.get("batched", ledger.batched)
    ledger.drain_wait = values.get("drain_wait", ledger.drain_wait)


def grading_argv(opts: Options, since: str) -> list[str]:
    """`argv` that grades the merged PR `opts` names, with no flag that merges or forks.

    Without `--await-merge`, the child's checkout is made after the merge, so it holds the
    merge commit's parent, the only base `classify.refuse_stale_code` compares under
    `CHILD_ENV`. So the child cannot find its own code stale again.
    """
    argv = ["--pr", opts.pr, "--since", since, "--ci-timeout", str(opts.ci_timeout)]
    if opts.tags:
        argv += ["--tags", opts.tags]
    if opts.verdict_file:
        argv += ["--verdict-file", opts.verdict_file]
    return argv


def land_fresh(
    primary: Path,
    argv: list[str],
    turn_fd: int | None = None,
    parent: str = "",
    pr_lock: PrLock | None = None,
    on_start: Callable[[], None] = lambda: None,
    git: Callable[..., subprocess.CompletedProcess[str]] = _git,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    stop_wait_s: float = STOP_WAIT_S,
) -> int:
    """Run `land.sh argv` from a new detached worktree of the primary at origin/master.

    Args:
      primary: the checkout whose refs the worktree shares, and that fetches origin/master.
      argv: the arguments for the checkout's `land.sh`, already without `--fresh`.
      turn_fd: the landing turn's locked descriptor, which the child landing inherits; the
        caller closes its own copy once this returns.
      parent: the caller's `parent_ledger`, which the child's ledger starts from; "" for a
        caller with no ledger of its own.
      pr_lock: the caller's PR lock; the child landing inherits its ssh session's pipe
        (`Held.session`), and so reads whether the lock ended, and its log (`Held.log`).
      on_start: called once the child landing runs, and so records its own ending however
        this call ends. A call that raises before then started no child.
      stop_wait_s: how long a stopped landing waits for its child before killing it.

    Returns:
      The child landing's exit code.

    Raises:
      CheckoutFailed: no child landing started, so nothing printed or recorded a verdict.
      Stopped: a SIGTERM or SIGINT arrived. The child got the same signal and has ended, or
        was killed after `stop_wait_s`, before the checkout is removed.
    """
    root = checkouts_root()
    root.mkdir(parents=True, exist_ok=True)
    sweep_dead_checkouts(primary, root, git)
    path = Path(tempfile.mkdtemp(prefix=CHECKOUT_PREFIX, dir=root))
    lock_fd = _hold(path)
    try:
        for step in (
            ["fetch", "--no-auto-maintenance", "-q", "origin", "master"],
            ["worktree", "add", "-q", "--detach", str(path), BASE],
        ):
            why = _failed(git, primary, step)
            if why:
                raise CheckoutFailed(
                    f"--fresh could not make a checkout of {BASE} (git {step[0]}: {why})"
                )
        print(
            f"land: landing from a fresh checkout of {BASE} at {path}", file=sys.stderr
        )
        env = {**os.environ, CHILD_ENV: "1"}
        fds = [lock_fd]
        session = pr_lock.session if pr_lock else None
        for fd, name in ((turn_fd, TURN_FD_ENV), (session, PR_LOCK_FD_ENV)):
            if fd is not None:
                fds.append(fd)
                env[name] = str(fd)
        if session is not None and pr_lock and pr_lock.log:
            env[PR_LOCK_LOG_ENV] = str(pr_lock.log)
        inherit: dict = {
            "env": env,
            "pass_fds": tuple(fds),
            # Its own process group, so `_stop_child` can kill the landing under `uv`.
            "start_new_session": True,
        }
        if parent:
            inherit["env"][LEDGER_ENV] = parent
        with dies_on_a_signal():
            try:
                child = popen([str(path / LAND_SH), *argv], **inherit)
            except OSError as exc:
                raise CheckoutFailed(
                    f"--fresh could not start {LAND_SH} in its checkout ({exc})"
                ) from exc
            try:
                on_start()
                return child.wait()
            except Stopped as stop:
                with holds_off_signals():
                    _stop_child(child, stop.signum, stop_wait_s)
                raise
    finally:
        with holds_off_signals():
            _remove(primary, path, git)
            os.close(lock_fd)


def _stop_child(child: subprocess.Popen, signum: int, wait_s: float) -> None:
    """Pass `signum` to `child` and wait `wait_s` for it to unwind, then kill its group.

    The child is `land.sh`, which execs `uv run`, and `uv run` passes SIGTERM on to the
    landing. A SIGKILL of `uv` alone would orphan that landing with the turn's descriptor, so
    the kill goes to the child's whole process group.
    """
    child.send_signal(signum)
    try:
        child.wait(timeout=wait_s)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()


def sweep_dead_checkouts(
    primary: Path,
    root: Path,
    git: Callable[..., subprocess.CompletedProcess[str]] = _git,
) -> list[Path]:
    """Remove each checkout under `root` whose lock no process holds, and return them.

    A landing killed by SIGKILL, or a reboot, skips `land_fresh`'s `finally`. Its lock dies
    with the last process holding it, so a free lock means no landing uses the checkout.
    """
    swept = []
    for path in sorted(root.glob(CHECKOUT_PREFIX + "*")):
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            continue
        finally:
            os.close(fd)
        _remove(primary, path, git)
        swept.append(path)
    if swept:
        print(
            f"land: removed {len(swept)} fresh checkout(s) a killed landing left in {root}",
            file=sys.stderr,
        )
    return swept


def _hold(path: Path) -> int:
    """An inheritable descriptor holding `path`'s exclusive lock, for the landing's lifetime."""
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.set_inheritable(fd, True)
    return fd


def _remove(
    primary: Path, path: Path, git: Callable[..., subprocess.CompletedProcess[str]]
) -> None:
    git(
        "worktree",
        "remove",
        "--force",
        str(path),
        cwd=primary,
        check=False,
        timeout=120,
    )
    shutil.rmtree(path, ignore_errors=True)
    git("worktree", "prune", cwd=primary, check=False, timeout=120)


@contextlib.contextmanager
def holds_off_signals() -> Generator[None]:
    """SIGTERM and SIGINT wait for the block to end, then raise `Stopped`.

    For a block that must run whole once begun: the wait on a stopped child, or the removal
    of a checkout a child landing may still be using. A signal during an exception already
    on its way out adds nothing, so only a block that ends normally raises.
    """
    held: list[int] = []

    def hold(signum: int, _frame: FrameType | None) -> None:
        held.append(signum)

    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    for sig in previous:
        signal.signal(sig, hold)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if held:
        raise Stopped(held[0])


@contextlib.contextmanager
def dies_on_a_signal() -> Generator[None]:
    """SIGTERM and SIGINT raise inside the block, so an enclosing `finally` still runs.

    Default SIGTERM disposition terminates the interpreter outright, skipping every `finally`
    -- which for `land_fresh` and `tools.gate_snapshot` leaves a worktree registered in the
    primary that nothing collects. It raises `Stopped`, a `KeyboardInterrupt`: `land.py`
    catches no `KeyboardInterrupt` (its own `finally` suppresses `Exception` only, so this
    propagates through it after the ledger row is written), and a SIGTERM'd landing and a
    Ctrl-C'd one stay on one path. The previous handlers are restored on the way out, because
    the test suite runs this in pytest's main thread.
    """

    def raise_it(signum: int, _frame: FrameType | None) -> Never:
        raise Stopped(signum)

    previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    for sig in previous:
        signal.signal(sig, raise_it)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _failed(
    git: Callable[..., subprocess.CompletedProcess[str]], cwd: Path, step: list[str]
) -> str:
    """Why `git step` failed in `cwd`, cut to its last 300 characters; "" when it succeeded."""
    try:
        done = git(*step, cwd=cwd, check=False, timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)[-300:]
    if done.returncode == 0:
        return ""
    return (
        " ".join((done.stdout + done.stderr).split())[-300:]
        or f"exit {done.returncode}"
    )
