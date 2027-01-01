"""The checkout every landing runs from: a detached worktree of origin/master, made for it.

The checkout a caller runs `land.sh` in is often a worktree branched hours before the merge. Its
readers would read the merge commit's layout with older code, and a reader from before
`k8s/services.yml` reads a merge commit as declaring no k8s tags at all. So the `land.sh` a caller
runs only starts the landing: `land_fresh` makes a checkout of origin/master, from the primary so
it shares the primary's refs, runs that checkout's `land.sh` with the same arguments, and removes
the checkout afterwards. `CHILD_ENV` tells that second `land.sh` that it runs in its own checkout.

A landing can outlive the code it started with, because it waits for CI, for its turn and for
other landings. It asks `behind` at the two places where that matters: before it forms a batch
(`batch_members.choose`), and before it grades a merged PR (`classify.grade_with_masters_code`).
Where it is behind it raises `Renew`, and land.py calls `renew`, which moves the checkout to
origin/master and replaces the landing with that checkout's `land.sh` in the same process.

A renewed landing keeps the landing turn: it inherits the turn's locked descriptor, named in
`TURN_FD_ENV`. It starts its ledger from the one it replaces, passed in `LEDGER_ENV`. Its line
adds the elapsed seconds so far to `wait_merge` and `total`, and its `turn_wait`, `batch` and
`batched` start where they stood. Its `t_start` stays its own, so its merge budgets and
`LAND_DEADLINE` count from the renewal.

DECIDED: master's landing code can be too broken to land its own repair. `LAND_HERE=1` then runs
the landing from the checkout `land.sh` was called in, with no fresh checkout and no renewal. Call
it from a checkout that holds all of master and the repair.

The checkout's `land.sh` is a child process, not an exec, so this process outlives it and the
`finally` removes the checkout whatever the child's exit code. Under `--detach`, land.py forks
first and runs this inside the fork, so the checkout lives until the landing ends.

The checkout lives under `checkouts_root()`. SIGTERM unwinds through the `finally` too. This
process first passes the signal to the child landing and waits for it to end, so the child
neither keeps the landing turn nor runs on in a removed checkout. A landing killed outright
leaves its checkout behind, so each checkout carries an `flock` that this process and the child
landing hold, and every landing first removes the checkouts no process holds.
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
from typing import TYPE_CHECKING, Never, NoReturn

from deploy_tools.land_lib.options import HERE_ENV, Options
from lib.git import git as _git, past_a_fetch_race

if TYPE_CHECKING:
    from deploy_tools.land_lib.ledger import Ledger

BASE = "origin/master"
LAND_SH = "scripts/deploy_tools/land.sh"
# The checkout this process runs from.
OWN_CHECKOUT = Path(__file__).resolve().parents[3]
# Every path the landing's own code can lie under.
CODE_PATHS = (
    "scripts",
    "hosts/lib",
    "hosts/components/gh-quota/files",
    "pyproject.toml",
    "uv.lock",
    ":(exclude,glob)**/tests/**",
)
# The landing turn's locked descriptor, which a renewed landing inherits (`turn._adopt`).
TURN_FD_ENV = "LAND_TURN_FD"
# The elapsed seconds, waits and merge of the landing that a renewed one goes on for.
LEDGER_ENV = "LAND_PARENT_LEDGER"
# Set for the landing `land_fresh` runs, which may move its checkout.
CHILD_ENV = "LAND_FRESH_CHILD"
# Each git step is a fetch or a local worktree change; ten minutes bounds a hung remote.
GIT_TIMEOUT_S = 600
# How long a stopped landing waits for its child to record its stop before killing it.
STOP_WAIT_S = 60
CHECKOUT_PREFIX = "land-fresh-"


# Where a landing's worktrees go.
LANDING_CACHE = "~/.cache/homelab"


def checkouts_root() -> Path:
    """The directory the fresh checkouts go in, under the landing user's `LANDING_CACHE`."""
    return Path(LANDING_CACHE).expanduser() / "land-fresh"


def starts_landing() -> bool:
    """Whether this `land.sh` only starts the landing, which a fresh checkout then runs."""
    return not (os.environ.get(CHILD_ENV) or os.environ.get(HERE_ENV))


def child_argv(argv: list[str], since: str) -> list[str]:
    """`argv` for the checkout's `land.sh`: without `--detach`, with `--since`.

    `--detach` is dropped because the caller has already forked when it asked for it. `since`
    is added when the caller resolved it and `argv` names none, so the child keeps the
    pre-merge tip a detached landing reads before it arms.
    """
    out = [a for a in argv if a != "--detach"]
    if since and not any(a == "--since" or a.startswith("--since=") for a in out):
        out += ["--since", since]
    return out


class Renew(Exception):
    """A landing whose code lags master, which goes on with master's.

    Attributes:
      argv: the arguments it goes on with; None for its own.
      turn_fd: the landing turn's locked descriptor, for a landing that holds the turn.
    """

    def __init__(
        self, why: str, argv: list[str] | None = None, turn_fd: int | None = None
    ) -> None:
        super().__init__(why)
        self.argv = argv
        self.turn_fd = turn_fd


class CheckoutFailed(Exception):
    """A checkout of origin/master could not be made or moved, or its `land.sh` not started."""


class Stopped(KeyboardInterrupt):
    """A SIGTERM or SIGINT that `dies_on_a_signal` turned into an unwind.

    Attributes:
      signum: the signal's number.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(f"signal {signum}")
        self.signum = signum


def ledger_so_far(ledger: "Ledger", now: float) -> str:
    """`LEDGER_ENV`'s value for the landing that renews the one `ledger` records, at time `now`.

    One `name=<int>` field per value, space-separated; a value the ledger never recorded is left
    out. `merged` is the seconds since the merge.
    """
    fields = {
        "elapsed": int(now - ledger.t_start) + ledger.inherited_s,
        "merged": None if ledger.t_merged is None else int(now - ledger.t_merged),
        "turn_wait": ledger.turn_wait,
        "batch": ledger.batch,
        "batched": ledger.batched,
    }
    return " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)


def inherit_ledger(ledger: "Ledger") -> None:
    """Start `ledger` from the one that `LEDGER_ENV` carries.

    Sets `continues`, `inherited_s` to the elapsed seconds so far, `t_merged` to when the PR
    was seen merged, and each wait it carries, and leaves `t_start` alone. A field that is not
    a whole number is skipped, and `ledger` is left alone when the variable is unset. Removes
    the variable, so no landing this one starts counts them again.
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
    ledger.batch = values.get("batch", ledger.batch)
    ledger.batched = values.get("batched", ledger.batched)


def grading_argv(opts: Options, since: str) -> list[str]:
    """`argv` that grades the merged PR `opts` names, with no flag that merges or forks."""
    argv = ["--pr", opts.pr, "--since", since, "--ci-timeout", str(opts.ci_timeout)]
    if opts.tags:
        argv += ["--tags", opts.tags]
    if opts.clear_deploy_hold:
        argv += ["--clear-deploy-hold"]
    if opts.verdict_file:
        argv += ["--verdict-file", opts.verdict_file]
    return argv


def behind(
    commit: str,
    root: Path = OWN_CHECKOUT,
    git: Callable[..., subprocess.CompletedProcess[str]] = _git,
) -> bool | None:
    """Whether this landing's checkout lacks a change to landing code that `commit` holds.

    A landing that has no checkout of its own (`HERE_ENV`) is never behind.

    Returns:
      None when git could not say.
    """
    if not os.environ.get(CHILD_ENV):
        return False
    held = git("merge-base", "--is-ancestor", commit, "HEAD", cwd=root, check=False)
    if held.returncode in (0, 1):
        if held.returncode == 0:
            return False
        moved = git(
            "diff", "--quiet", "HEAD", commit, "--", *CODE_PATHS, cwd=root, check=False
        )
        if moved.returncode in (0, 1):
            return moved.returncode == 1
    return None


def renew(
    argv: list[str],
    so_far: str,
    turn_fd: int | None = None,
    root: Path = OWN_CHECKOUT,
    git: Callable[..., subprocess.CompletedProcess[str]] = _git,
    execve: Callable[[str, list[str], dict[str, str]], NoReturn] = os.execve,
) -> NoReturn:
    """Move this landing's checkout to origin/master and go on as its `land.sh argv`.

    Args:
      so_far: `ledger_so_far` of the landing that this call ends.
      turn_fd: the landing turn's locked descriptor, which the landing keeps.

    Raises:
      CheckoutFailed: the checkout did not move or its `land.sh` did not start. The landing
        still runs its own code, and still holds the turn.
    """
    _run_steps(
        git,
        root,
        "move this landing's checkout to",
        ["checkout", "-q", "--detach", BASE],
    )
    env = {**os.environ, LEDGER_ENV: so_far}
    if turn_fd is not None:
        os.set_inheritable(turn_fd, True)
        env[TURN_FD_ENV] = str(turn_fd)
    script = str(root / LAND_SH)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        execve(script, [script, *argv], env)
    except OSError as exc:
        raise CheckoutFailed(
            f"could not start {LAND_SH} in this landing's checkout ({exc})"
        ) from exc


def _run_steps(
    git: Callable[..., subprocess.CompletedProcess[str]],
    cwd: Path,
    what: str,
    step: list[str],
) -> None:
    """Fetch origin/master, then run `git step`, both in `cwd`.

    Raises:
      CheckoutFailed: either failed, so the landing could not `what` origin/master.
    """
    for args in (["fetch", "--no-auto-maintenance", "-q", "origin", "master"], step):
        why = _failed(git, cwd, args)
        if why:
            raise CheckoutFailed(f"could not {what} {BASE} (git {args[0]}: {why})")


def land_fresh(
    primary: Path,
    argv: list[str],
    git: Callable[..., subprocess.CompletedProcess[str]] = _git,
    popen: Callable[..., subprocess.Popen] = subprocess.Popen,
    stop_wait_s: float = STOP_WAIT_S,
) -> int:
    """Run `land.sh argv` from a new detached worktree of the primary at origin/master.

    Args:
      primary: the checkout whose refs the worktree shares, and that fetches origin/master.
      argv: the arguments for the checkout's `land.sh` (`child_argv`).
      stop_wait_s: how long a stopped landing waits for its child before killing it.

    Returns:
      The landing's exit code.

    Raises:
      CheckoutFailed: no landing started, so nothing printed or recorded a verdict.
      Stopped: a SIGTERM or SIGINT arrived. The child got the same signal and has ended, or
        was killed after `stop_wait_s`, before the checkout is removed.
    """
    root = checkouts_root()
    root.mkdir(parents=True, exist_ok=True)
    sweep_dead_checkouts(primary, root, git)
    path = Path(tempfile.mkdtemp(prefix=CHECKOUT_PREFIX, dir=root))
    lock_fd = _hold(path)
    try:
        _run_steps(
            git,
            primary,
            "make a checkout of",
            ["worktree", "add", "-q", "--detach", str(path), BASE],
        )
        print(
            f"land: landing from a fresh checkout of {BASE} at {path}", file=sys.stderr
        )
        env = {**os.environ, CHILD_ENV: "1"}
        # The caller's virtualenv, which `uv run` in the checkout warns about and ignores.
        env.pop("VIRTUAL_ENV", None)
        child = None
        with dies_on_a_signal():
            try:
                with holds_off_signals():
                    child = popen(
                        [str(path / LAND_SH), *argv],
                        env=env,
                        pass_fds=(lock_fd,),
                        # Its own process group, so `_stop_child` can kill the landing under `uv`.
                        start_new_session=True,
                    )
                return child.wait()
            except OSError as exc:
                raise CheckoutFailed(
                    f"could not start {LAND_SH} in its fresh checkout ({exc})"
                ) from exc
            except Stopped as stop:
                if child:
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


@contextlib.contextmanager
def holds_off_signals() -> Generator[None]:
    """SIGTERM and SIGINT wait for the block to end, then arrive.

    For a block that must run whole once begun: the start of a process this one must stop, the
    wait on a stopped child, or the removal of a checkout a child landing may still be using.
    The signal goes to the handler from before the block: `dies_on_a_signal` raises `Stopped`,
    and a block around this one holds it on. A signal during an exception already on its way
    out adds nothing, so only a block that ends normally passes one on.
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
        signal.raise_signal(held[0])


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
        done = past_a_fetch_race(
            lambda: git(*step, cwd=cwd, check=False, timeout=GIT_TIMEOUT_S)
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)[-300:]
    if done.returncode == 0:
        return ""
    return (
        " ".join((done.stdout + done.stderr).split())[-300:]
        or f"exit {done.returncode}"
    )
