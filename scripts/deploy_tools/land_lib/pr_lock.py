"""The PR lock: one live landing of a PR at a time, whatever host or user started it.

Two landings of one PR do the same work twice. The merge is pinned to a head, so the PR
merges once, but the second landing holds a place in the line and a landing slot for nothing.
So `land.py:main` takes this lock before it forks or merges, and a landing that finds it
held ends `refused` with exit 75 and names the landing that holds it.

The lock is an advisory lock on `homelab-land-pr-<n>.lock`, beside the turn (`turn.py`). It ends
with the landing's process, so a landing that dies frees it, and a file left behind refuses
nothing. Nothing removes the files: /run/lock is a tmpfs.

The holder writes one JSON line into the file: its host, pid, user and, when detached, its
log. A refused landing prints it. The file is mode 0666 so that a landing run by one user can
write its record into a file another user's landing created.

`--detach` takes the lock in the caller's process and the detached landing inherits it
(`Held.pass_on`), so the caller reads a refusal in the foreground. A landing that runs
another `land.sh` for its own PR, from a fresh checkout (`fresh.py`), names the PR in
`HELD_ENV`, and that child takes no lock of its own.

The lock is not a safety gate. A landing that cannot open the file goes on without it.
"""

import fcntl
import json
import os
import pwd
import sys
from dataclasses import dataclass
from pathlib import Path

from deploy_tools.land_lib.lock_files import lock_dir, lock_name

# The PR whose lock an ancestor landing of this process holds.
HELD_ENV = "LAND_PR_LOCK_HELD"


def _lock(path: str) -> tuple[int | None, str]:
    """Open a PR's lock file and lock it without waiting.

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
    """Replace the record in a locked PR lock file."""
    os.ftruncate(fd, 0)
    os.pwrite(fd, record.strip().encode(), 0)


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

    def refusal(self, pr: str) -> str:
        """Why a second landing of `pr` did not start, and the command that waits instead."""
        text = (
            f"PR #{pr} — another landing of it is live ({self.named()}); nothing is "
            "merged and no second landing started"
        )
        if not self.pid:
            return f"{text}. Wait on it with `cc-wait land {pr}`"
        if not self.log:
            return f"{text}. Re-run the same command once pid {self.pid} has ended"
        # The refusal of a landing asked for on another host is read there (`remote.py`).
        return (
            f"{text}. Wait on it with `cc-wait land {pr} --log {self.log}`, run on "
            f"{self.host}"
        )


class Held:
    """A PR lock this landing holds until its process ends.

    Attributes:
        keep: the locked descriptor, which a fork must leave open to go on holding the lock.
    """

    def __init__(self, pr: str, hostname: str, fd: int) -> None:
        self._pr, self._hostname, self._fd = pr, hostname, fd
        self._passed_on = False
        self.keep = (fd,)
        os.environ[HELD_ENV] = pr
        self._record(os.getpid())

    def _record(self, pid: int, log: Path | None = None) -> None:
        record = {
            "host": self._hostname,
            "pid": pid,
            "user": pwd.getpwuid(os.geteuid()).pw_name,
            "log": str(log or ""),
        }
        try:
            _write(self._fd, json.dumps(record))
        except OSError as exc:
            print(
                f"land: could not record who holds PR #{self._pr}'s lock ({exc})",
                file=sys.stderr,
            )

    def release(self) -> None:
        """Give the lock up. A landing calls it once, in the process that holds the lock."""
        os.environ.pop(HELD_ENV, None)
        if not self._passed_on:
            os.close(self._fd)

    def pass_on(self, pid: int, log: Path) -> None:
        """Leave the lock to the detached landing `pid`, forked from this process.

        The fork holds the lock through its own copy of `keep`, so this closes only this
        process's copy. `release` does nothing after it.

        Args:
            log: the log the landing writes, which a refused landing names.
        """
        self._record(pid, log)
        self.release()
        self._passed_on = True


def take(pr: str, hostname: str) -> Held | Holder | None:
    """Take the lock of `pr` without waiting, for a landing on the host named `hostname`.

    Returns:
        The lock, or the landing that holds it. None when an ancestor landing of this process
        holds it (`HELD_ENV`), and when the lock cannot be opened: this landing goes on
        without it.
    """
    if os.environ.get(HELD_ENV) == pr:
        return None
    try:
        fd, holder = _lock(str(lock_dir() / lock_name(pr)))
    except OSError as exc:
        print(
            f"land: could not take PR #{pr}'s landing lock ({exc}); going on without it",
            file=sys.stderr,
        )
        return None
    return Holder.parse(holder) if fd is None else Held(pr, hostname, fd)
