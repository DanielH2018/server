"""The PR lock: one live landing of a PR at a time, across both hosts and every user.

Two landings of one PR do the same work twice. The merge is pinned to a head, so the PR
merges once, but the second landing holds a place in the line and a landing slot for nothing.
So `land.py:main` takes this lock before it forks or merges, and a landing that finds it
held ends `refused` with exit 75 and names the landing that holds it.

The lock is an advisory lock on `homelab-land-pr-<n>.lock` on `TURN_HOST`, beside the turn
(`turn.py`). A landing there locks the file itself. A landing on another host holds the same
lock through an ssh session that lasts as long as the landing. Either way the lock ends with
the landing's process, so a landing that dies frees it, and a file left behind refuses
nothing. Nothing removes the files: /run/lock is a tmpfs.

sshd on `TURN_HOST` never probes a client, so a host that loses power or its network sends
no close. A landing on another host therefore writes a blank heartbeat line into the session
every `turn.HEARTBEAT_S`, as the turn does, and the script on `TURN_HOST` frees the lock once
three intervals pass without a line.

The holder writes one JSON line into the file: its host, pid, user and, when detached, its
log. A refused landing prints it. The file is mode 0666 so that a landing run by one user can
write its record into a file another user's landing created.

`--detach` takes the lock in the caller's process and the detached landing inherits it
(`Held.pass_on`), so the caller reads a refusal in the foreground. A fork inherits no thread,
so the detached landing starts its own heartbeat (`Held.for_fork`). A landing that runs
another `land.sh` for its own PR, from a fresh checkout (`fresh.py`), names the PR in
`HELD_ENV`, and that child takes no lock of its own. When the parent holds the lock over ssh,
the child inherits the session's stdin pipe, named in `fresh.PR_LOCK_FD_ENV`, and adopts the
lock (`_adopted`). The parent goes on writing the heartbeat and keeps its record. The child
reads whether the session ended before its merge, and takes the lock again itself. A detached
parent names its log in `fresh.PR_LOCK_LOG_ENV`, so the child's new record names it too.

The lock is not a safety gate. A landing that cannot reach `TURN_HOST` or open the file goes
on without it. A lock held over ssh ends early when its ssh session does, such as when the
landing stops writing its heartbeat for three intervals. Just before its merge, the landing
reads whether that session has ended (`Held.lost`), and when it has, it takes the lock again
(`keep`). It ends `refused` when another landing of the PR took the lock in between, and goes
on without the lock when `TURN_HOST` does not answer. The read looks at the session's stdin
pipe, not the ssh process, because a `--detach` landing is a fork that the ssh process is not
a child of.

`LAND_TURN_DIR` moves the lock with the turn, so a test never takes a real one.
"""

import fcntl
import inspect
import json
import os
import pwd
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lib.exit_codes import LAND_GAVE_UP

from deploy_tools.land_lib import turn
from deploy_tools.land_lib.fresh import PR_LOCK_FD_ENV, PR_LOCK_LOG_ENV
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import Cause, Verdict, say
from deploy_tools.land_lib.serial_lock import (
    LOCK_DIR,
    TURN_DIR_ENV,
    TURN_HOST,
    is_turn_host,
    lock_name,
)

# The PR whose lock an ancestor landing of this process holds.
HELD_ENV = "LAND_PR_LOCK_HELD"


def _lock(path: str) -> tuple[int | None, str]:
    """Open a PR's lock file and lock it without waiting.

    It names nothing but `os` and `fcntl`, because `_HOLD` runs this source on `TURN_HOST`.

    Returns:
        The locked descriptor and "", or None and the record of the landing that holds the
        lock.

    Raises:
        OSError: The file can be neither opened nor created, or is a link.
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666)
            os.fchmod(fd, 0o666)  # the umask would keep another user's record out
        except FileExistsError:
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        holder = os.pread(fd, 4096, 0).decode(errors="replace").strip()
        os.close(fd)
        return None, holder
    except OSError:
        os.close(fd)
        raise
    os.ftruncate(fd, 0)  # a dead landing's record
    return fd, ""


def _write(fd: int, record: str) -> None:
    """Replace the record in a locked PR lock file. `_HOLD` runs this source too."""
    os.ftruncate(fd, 0)
    os.pwrite(fd, record.strip().encode(), 0)


# argv: the heartbeat interval in seconds, then the lock file. A blank line is a heartbeat.
_HOLD = f"""import fcntl, os, select, sys
{inspect.getsource(_lock)}
{inspect.getsource(_write)}
fd, holder = _lock(sys.argv[2])
print("held" if fd is not None else "busy " + holder, flush=True)
rest = b""
while fd is not None and select.select([0], [], [], 3 * float(sys.argv[1]))[0]:
    got = os.read(0, 4096)
    if not got:
        break
    *records, rest = (rest + got).split(b"\\n")
    for record in records:
        if record.strip():
            _write(fd, record.decode(errors="replace"))
"""


@dataclass(frozen=True)
class Holder:
    """The landing that holds a PR's lock, as its record names it; "" for a field unread.

    Attributes:
        log: the log of a detached landing. A landing run without `--detach` has none.
    """

    host: str = ""
    pid: str = ""
    user: str = ""
    log: str = ""

    @classmethod
    def parse(cls, record: str) -> "Holder":
        """The holder a record names; an empty one for a record that does not parse."""
        try:
            fields = json.loads(record)
            return cls(*(str(fields.get(k) or "") for k in cls.__dataclass_fields__))
        except ValueError, AttributeError:
            return cls()

    def named(self) -> str:
        """The landing that holds the lock, as a refusal names it."""
        if not self.pid:
            return "its holder has written no record yet"
        who = f"host {self.host}, pid {self.pid}, user {self.user}"
        return who + (
            f", log {self.log}" if self.log else ", no log: it runs without --detach"
        )

    def refusal(self, pr: str, hostname: str) -> str:
        """Why a second landing of `pr` did not start, and the command that waits instead."""
        if not self.pid:
            wait = f"cc-wait land {pr}"
        else:
            wait = f"cc-wait land {pr} --log {self.log}" if self.log else ""
        text = (
            f"PR #{pr} — another landing of it is live ({self.named()}); nothing is "
            "merged and no second landing started"
        )
        if not wait:
            return f"{text}. Re-run the same command once pid {self.pid} has ended"
        other = self.host and self.host.split(".")[0] != hostname.split(".")[0]
        return f"{text}. Wait on it with `{wait}`" + (
            f", run on {self.host}" if other else ""
        )


@dataclass(frozen=True)
class _Taken:
    """One take of a PR lock: the calls that use it and end it.

    Attributes:
        keep: the descriptors a fork must leave open to go on holding the lock.
        write: replaces the holder's record.
        end: ends the lock. In a process forked from the one that took it, it closes only
            `keep`: the fork closed every other descriptor (`detach.close_inherited`).
        drop: closes this process's copies of the lock, which a fork goes on holding.
        beat: starts a heartbeat in the calling process and returns the call that stops it.
        lost: whether the lock has ended unasked, because its ssh session ended.
        session: the ssh session's stdin pipe, which a child landing adopts; None for a lock
            held on this host.
    """

    keep: tuple[int, ...]
    write: Callable[[str], None]
    end: Callable[[], None]
    drop: Callable[[], None]
    beat: Callable[[], Callable[[], None]]
    lost: Callable[[], bool]
    session: int | None = None


def _nothing() -> None:
    pass


def _no() -> bool:
    return False


# A lock this landing went on without, after its session ended.
_NONE = _Taken((), lambda _: None, _nothing, _nothing, lambda: _nothing, _no)


class Held:
    """A PR lock this landing holds until its process ends.

    Attributes:
        keep: the descriptors a fork must leave open to go on holding the lock.
    """

    def __init__(
        self,
        pr: str,
        hostname: str,
        taken: _Taken,
        grab: Callable[[], _Taken | str],
        log: Path | None = None,
    ) -> None:
        self._pr, self._hostname, self._grab = pr, hostname, grab
        self._log = log
        self._passed_on = False
        # Kept referenced: in a fork, their pipes name descriptors the fork closed, which a
        # later session may reuse, and a pipe that is collected closes its descriptor.
        self._ended: list[_Taken] = []
        os.environ[HELD_ENV] = pr
        self._hold(taken)

    def _hold(self, taken: _Taken) -> None:
        self._taken, self.keep = taken, taken.keep
        self._record(os.getpid())
        self._stop_beat = taken.beat()

    def _record(self, pid: int) -> None:
        record = {
            "host": self._hostname,
            "pid": pid,
            "user": pwd.getpwuid(os.geteuid()).pw_name,
            "log": str(self._log or ""),
        }
        try:
            self._taken.write(json.dumps(record))
        except OSError as exc:
            print(
                f"land: could not record who holds PR #{self._pr}'s lock ({exc})",
                file=sys.stderr,
            )

    def release(self) -> None:
        """Give the lock up. A landing calls it once, in the process that holds the lock."""
        os.environ.pop(HELD_ENV, None)
        self._stop_beat()
        if not self._passed_on:
            self._taken.end()

    def pass_on(self, pid: int) -> None:
        """Leave the lock to the detached landing `pid`, forked from this process.

        The fork holds the lock through its own copies of `keep`, so this closes only this
        process's copies. `release` does nothing after it.
        """
        self._record(pid)
        os.environ.pop(HELD_ENV, None)
        self._taken.drop()
        self._passed_on = True

    def for_fork(self, log: Path) -> Callable[[], None]:
        """The call a process forked from this one makes first, to go on holding the lock.

        Call it just before the fork, with the log the fork writes. It stops this process's
        heartbeat, so the fork copies no thread. The fork inherits `keep` but no thread, so the
        call this returns starts the fork's own heartbeat.
        """
        self._log = log
        self._stop_beat()

        def start() -> None:
            self._stop_beat = self._taken.beat()

        return start

    @property
    def log(self) -> Path | None:
        """The log of the detached landing that holds the lock; None without `--detach`."""
        return self._log

    def lost(self) -> bool:
        """Whether the lock has ended unasked: its ssh session ended (`turn.session_ended`)."""
        return self._taken.lost()

    @property
    def session(self) -> int | None:
        """The descriptor a child landing of this PR inherits to adopt the lock (`_adopted`).

        None for a lock held on this host, which no session can lose, and for one this landing
        went on without.
        """
        return self._taken.session

    def take_back(self) -> Holder | None:
        """End the lock whose session ended (`lost`), and take it again.

        Returns:
            The landing that took the lock in between, or None: this landing holds the lock
            again, or goes on without it because `TURN_HOST` did not answer.
        """
        self._stop_beat()
        self._taken.end()
        self._ended.append(self._taken)
        self._taken = _NONE
        try:
            got = self._grab()
        except (OSError, subprocess.SubprocessError) as exc:
            print(
                f"land: could not take PR #{self._pr}'s landing lock back ({exc}); going "
                "on without it",
                file=sys.stderr,
            )
            return None
        if isinstance(got, str):
            return Holder.parse(got)
        self._hold(got)
        return None


def keep(ln: Landing) -> None:
    """Take `ln`'s PR lock back before the merge, once the ssh session that held it ended.

    Raises:
        Outcome: `refused`, exit 75, when another landing of the PR took the lock in between.
    """
    held = ln.pr_lock
    if not held or not held.lost():
        return
    say(
        f"the ssh session that held PR #{ln.opts.pr}'s landing lock ended; taking it again"
    )
    holder = held.take_back()
    if holder:
        ln.ledger.cause = Cause.LANDING_LIVE
        ln.die(
            f"another landing of it took its lock once this landing's ssh session for the "
            f"lock ended ({holder.named()}); nothing is merged",
            LAND_GAVE_UP,
            Verdict.REFUSED,
        )


def _take_here(path: Path) -> _Taken | str:
    fd, holder = _lock(str(path))
    if fd is None:
        return holder

    def close() -> None:
        os.close(fd)

    return _Taken(
        (fd,), lambda record: _write(fd, record), close, close, lambda: _nothing, _no
    )


def _take_over_ssh(path: Path, beat: float) -> _Taken | str:
    answer, session, end = turn.hold_over_ssh(TURN_HOST, _HOLD, [str(beat), str(path)])
    if answer != "held":
        end()
        if answer.split(" ", 1)[0] == "busy":
            return answer.removeprefix("busy").strip()
        raise OSError(f"ssh {TURN_HOST}: answered {answer!r}")
    pipes = [p for p in (session.stdin, session.stdout, session.stderr) if p]
    stdin = pipes[0]
    fd, taker = stdin.fileno(), os.getpid()

    def write(record: str) -> None:
        # One write on a pipe is atomic, so a heartbeat from another writer cannot split it.
        os.write(fd, (record + "\n").encode())

    def end_session() -> None:
        if os.getpid() == taker:
            end()
        else:
            stdin.close()

    def drop() -> None:
        for pipe in pipes:
            pipe.close()

    return _Taken(
        (fd,),
        write,
        end_session,
        drop,
        lambda: turn.start_heartbeat(stdin, beat),
        lambda: turn.session_ended(fd),
        fd,
    )


def _adopted(fd: int) -> _Taken:
    """The lock a parent landing holds through the session whose stdin pipe `fd` writes into.

    The parent writes the heartbeat and its record, so this writes neither. Ending it closes
    only this process's copy of the pipe.
    """

    def close() -> None:
        os.close(fd)

    return _Taken(
        (fd,),
        lambda _: None,
        close,
        close,
        lambda: _nothing,
        lambda: turn.session_ended(fd),
        fd,
    )


def _inherited_session() -> int | None:
    """The parent's session pipe this landing inherited (`PR_LOCK_FD_ENV`), or None.

    It removes the variable, so no landing this one starts reads a descriptor it never got.
    """
    named = os.environ.pop(PR_LOCK_FD_ENV, "")
    if not named:
        return None
    try:
        fd = int(named)
        if stat.S_ISFIFO(os.fstat(fd).st_mode):
            return fd
    except OSError, ValueError:
        pass
    print(
        f"land: {PR_LOCK_FD_ENV}={named} names no pipe; this landing cannot read whether "
        "its parent's PR lock ended",
        file=sys.stderr,
    )
    return None


def take(
    pr: str,
    hostname: str,
    directory: Path = LOCK_DIR,
    beat: float = turn.HEARTBEAT_S,
) -> Held | Holder | None:
    """Take the lock of `pr` without waiting, for a landing on the host named `hostname`.

    Args:
        directory: where the lock files are on `TURN_HOST`; a test passes its own.
        beat: the seconds between heartbeats of a lock held over ssh; a test shortens it.

    Returns:
        The lock, or the landing that holds it. When an ancestor landing of this process
        holds it (`HELD_ENV`), the lock that landing passed down (`_adopted`), or None when it
        passed none. None too when the lock cannot be opened: this landing goes on without it.
    """
    moved = os.environ.get(TURN_DIR_ENV)
    path = (Path(moved) if moved else directory) / lock_name(pr)

    def grab() -> _Taken | str:
        if moved or is_turn_host(hostname):
            return _take_here(path)
        return _take_over_ssh(path, beat)

    if os.environ.get(HELD_ENV) == pr:
        log = os.environ.pop(PR_LOCK_LOG_ENV, "")
        session = _inherited_session()
        if session is None:
            return None
        return Held(pr, hostname, _adopted(session), grab, Path(log) if log else None)
    try:
        got = grab()
    except (OSError, subprocess.SubprocessError) as exc:
        print(
            f"land: could not take PR #{pr}'s landing lock ({exc}); going on without it",
            file=sys.stderr,
        )
        return None
    if isinstance(got, str):
        return Holder.parse(got)
    return Held(pr, hostname, got, grab)
