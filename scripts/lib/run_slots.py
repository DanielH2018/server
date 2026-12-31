"""Test slots: how many heavy checks run at once on the control-plane host.

Pytest and pyright runs on `inventory_lists.K8S_HOST` share two slots, whoever starts them: a
session, a commit hook, a fan-out batch or a cron. `hold` waits for one, so a run over the
bound queues rather than fails. On any other host it does nothing.

The second slot opens only while the host has `SECOND_SLOT_FLOOR_BYTES` of `MemAvailable`. The
first never waits on memory, so the queue always drains.

Runs get their slots in the order they came. The first in line holds `QUEUE_NAME` while it polls
the slots, and the kernel queues the others behind that lock. A run from a checkout that takes no
`QUEUE_NAME` can still take a slot out of turn.

A slot is a `flock` on a file, so a killed run frees its slot. A run whose ancestor holds a slot
takes none: a test that starts its own pytest would otherwise wait for its parent forever.
`/proc/locks` names the holders, so this holds for a child whose environment was cleared.

A run that holds a slot gets a CPU-time limit of `CPU_LIMIT_S` for each of its processes, so one
stuck in a loop ends and frees its slot.

`tests/slot_gate.py` takes a slot for every pytest run, and `scripts/dev/run_slot.py` for any
other command. `docs/claude/sessions/claude-code-rc-caps.md`, *Two test slots on daniel-box*,
has the measurements.

Typical usage example:

    with run_slots.hold() as waited:
        subprocess.run(["pyright"], check=False)
"""

import contextlib
import os
import resource
import socket
import sys
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path

from lib import flock
from lib.inventory_lists import K8S_HOST
from lib.progress import OnChange

# Moves the slots into a directory on this host, whatever the host, so a test takes no real one.
DIR_ENV = "HOMELAB_RUN_SLOT_DIR"
SLOT_NAMES = ("homelab-run-slot-0.lock", "homelab-run-slot-1.lock")
QUEUE_NAME = "homelab-run-slot-queue.lock"
# DECIDED: two slots, the second only at 8 GiB of MemAvailable (operator ruling, 2026-12-22). Two
# unconditional slots admit about 6 GiB of runs, and one slot queues 27-42% of them. A memory
# check with no count admits every run that starts together.
SECOND_SLOT_FLOOR_BYTES = 8 * 1024**3
POLL_S = 1.0
CPU_LIMIT_S = 2 * 60 * 60
_MEMINFO = Path("/proc/meminfo")


@dataclass(frozen=True)
class Holder:
    """A process that holds a slot."""

    pid: int
    command: str
    cwd: str

    def __str__(self) -> str:
        return f"pid {self.pid} in {self.cwd}: {self.command}"


def slot_dir(hostname: str | None = None) -> Path | None:
    """The slot files' directory on the host `hostname`, or None where there is no bound.

    Args:
        hostname: The host to answer for; None is this one.
    """
    moved = os.environ.get(DIR_ENV)
    if moved:
        return Path(moved)
    here = (hostname or socket.gethostname()).split(".")[0]
    return Path("/run/lock") if here == K8S_HOST else None


def mem_available(meminfo: Path = _MEMINFO) -> int:
    """The host's `MemAvailable` in bytes, or 0 when it cannot be read."""
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError, ValueError, IndexError:
        pass
    return 0


def slots_open(available: int) -> int:
    """How many slots a host with `available` bytes of `MemAvailable` offers."""
    return len(SLOT_NAMES) if available >= SECOND_SLOT_FLOOR_BYTES else 1


def _holder(pid: int) -> Holder:
    proc = Path(f"/proc/{pid}")
    try:
        argv = (proc / "cmdline").read_bytes().replace(b"\0", b" ")
        # One line: an argument such as a `python -c` script holds newlines of its own.
        command = " ".join(argv.decode(errors="replace").split())
    except OSError:
        command = "unknown command"
    try:
        cwd = str((proc / "cwd").readlink())
    except OSError:
        cwd = "a directory this user cannot read"
    return Holder(pid, command[:120], cwd)


def holders(directory: Path) -> list[Holder]:
    """The processes that hold a slot in `directory`."""
    pids = [flock.holder_pid(str(directory / name)) for name in SLOT_NAMES]
    return [_holder(pid) for pid in pids if pid is not None]


def _family() -> list[int]:
    """This process, its parent, and so on up."""
    pids: list[int] = []
    pid = os.getpid()
    while pid > 0 and pid not in pids:
        pids.append(pid)
        try:
            # The command name in parentheses may itself hold spaces and parentheses.
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rpartition(")")[2].split()[1])
        except OSError:
            break
    return pids


def announce(line: str) -> None:
    """Print `line` on stderr, and on the stderr of the `git` command this process runs under.

    prek shows a hook's output only once the hook has failed, so without the second copy a
    commit that waits for a slot looks hung.
    """
    print(line, file=sys.stderr, flush=True)
    for pid in _family():
        stderr = Path(f"/proc/{pid}/fd/2")
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip() != "git":
                continue
            if not stderr.samefile("/proc/self/fd/2"):
                # Not blocking: a full pipe must not hold up the run.
                fd = os.open(stderr, os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK)
                try:
                    os.write(fd, f"{line}\n".encode())
                finally:
                    os.close(fd)
        except OSError:
            pass
        return


@contextlib.contextmanager
def _cpu_limited() -> Generator[None]:
    """Limit the CPU time of this process, and of each child it starts in the `with` body."""
    soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
    limits = [CPU_LIMIT_S, *(n for n in (soft, hard) if n != resource.RLIM_INFINITY)]
    resource.setrlimit(resource.RLIMIT_CPU, (min(limits), hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))


def _take(
    directory: Path,
    say: Callable[[str], None],
    available: Callable[[], int],
    sleep: Callable[[float], None],
) -> tuple[int, float]:
    """Wait in line for a slot in `directory`.

    Returns:
        The slot's locked descriptor, and the seconds the run waited.

    Raises:
        OSError: A lock file or `/proc/locks` cannot be read.
    """
    paths = [str(directory / name) for name in SLOT_NAMES]
    progress = OnChange(say)
    began = time.monotonic()
    waited = 0.0
    queue = flock.lock_file(str(directory / QUEUE_NAME))
    if queue is None:
        progress(_waiting(directory, "another run is ahead in line; "))
        queue = flock.lock_file(str(directory / QUEUE_NAME), wait=True)
        waited = time.monotonic() - began
    try:
        while (
            fd := flock.lock_below(paths, offered := slots_open(available()))
        ) is None:
            shut = max(offered, len(holders(directory))) < len(SLOT_NAMES)
            why = "the second opens at 8 GiB of MemAvailable; " if shut else ""
            progress(_waiting(directory, why))
            sleep(POLL_S)
            waited = time.monotonic() - began
    finally:
        if queue is not None:
            os.close(queue)
    return fd, waited


@contextlib.contextmanager
def hold(
    say: Callable[[str], None] = announce,
    available: Callable[[], int] = mem_available,
    sleep: Callable[[float], None] = time.sleep,
) -> Generator[float]:
    """Hold a slot for the `with` body, waiting in line for one first.

    Args:
        say: Gets a line when the wait starts, when its reason changes and when it ends.
        available: Reads the host's `MemAvailable` in bytes.
        sleep: Waits between two tries.

    Yields:
        The seconds the run waited: 0.0 when it took a slot at once or needed none.
    """
    directory = slot_dir()
    if directory is None or {h.pid for h in holders(directory)} & set(_family()):
        yield 0.0
        return
    try:
        fd, waited = _take(directory, say, available, sleep)
    except OSError as exc:
        say(f"no test slot taken, running without one: {exc}")
        yield 0.0
        return
    if waited:
        say(f"got a test slot after {waited:.0f}s")
    try:
        with _cpu_limited():
            yield waited
    finally:
        os.close(fd)


def _waiting(directory: Path, why: str = "") -> str:
    held = "; ".join(map(str, holders(directory))) or "a run that just ended"
    return f"waiting for a test slot ({why}held by {held})"


def status(directory: Path | None) -> str:
    """One count line for the slots in `directory`, then a line per holder."""
    if directory is None:
        return f"no test slots on this host; only {K8S_HOST} has them"
    held = holders(directory)
    available = mem_available()
    count = (
        f"{len(held)} of {slots_open(available)} open test slots held, "
        f"{available / 1024**3:.1f} GiB MemAvailable"
    )
    return "\n".join([count, *(f"  {h}" for h in held)])
