"""The landing turn: one landing at a time from a PR's CI run to its merge.

A PR's CI run tests the tree of master with the PR merged in. Master's own run after the merge
skips its jobs only when the merge made that same tree (`scripts/dev/tested_tree.py`), so
master must stay where the PR's run found it. A landing that holds the turn starts its PR's
one run on the master of that moment (`merge._start_run`), waits for it and merges, and no
other landing that takes turns merges in between. `docs/deploy/ci/ci-throughput.md` has the
measurements: a merge cost 1.4 pull-request runs and 0.7 full master runs before the turn,
against one run with it.

The turn is an advisory lock on one file on `TURN_HOST`. A landing there locks the file itself.
A landing on another host holds the same lock through an ssh session that lasts as long as
the landing, so both hosts take turns with each other. That session is the one its poll stood
in the line through: one ssh command stands, prints the tickets, and tries the lock only once
the landing writes `try` (`_OneSession`). Either way the lock ends with the
landing's process, so a landing that dies gives the turn up. sshd on `TURN_HOST` never probes
a client, so a host that loses power or its network sends no close. A landing on another host
therefore writes a heartbeat into the session every `HEARTBEAT_S`, and the script on
`TURN_HOST` frees the lock once three intervals pass without one. A landing that is alive but
silent for that long loses the lock, and its session ends within the same three intervals:
the script exits, or the ssh client's own keepalives fail. So before each merge, a landing that
holds the turn over ssh reads whether its session has ended (`SshLock.lost`), and when it has,
it gives the turn back and asks for it again (`merge.await_merge`). The landing slots, the
serial lock (`slots.py`) and the PR lock (`pr_lock.py`) are held over ssh the same way, and a
landing reads each of them before the step that relies on it.

A landing asks for the turn when it is ready to use it (`merge.await_merge`): before the one
run of a head that has had none, and otherwise once its head is green. It never holds the
turn while a run that started before it finishes, nor through a rate-limit wait: it gives the
turn back for the wait's length and asks for it again before it goes on
(`Landing.without_turn`). It asks again with the ticket it first took, so it keeps its order.
A draft that has not been marked ready also asks again with its head, so a holder can still
stack it.

The turn is served first come, first served. Every landing that waits stands in the line
beside the lock (`line.py`) with its ticket, and tries a free turn only when no fresh place
holds an older one (`core/queue_machine.py`'s `schedule`). A waiter that dies stops deferring
others once its place goes stale, after `line.FRESH_S`. The `flock` stays the only mutual
exclusion: no lock guards the tickets.

A landing that waits with a draft names the draft's head in its place, so the landing that
holds the turn can test that head with its own. A landing whose place reads `merged` stops
waiting: the holder merged its PR. One whose place reads `alone` stands on with no head and
waits for the turn: a batch that tested its PR was not green and the holder's own run was not
red, and it forms no batch of its own (`batch.py`). One whose place reads `split` waits on in
the line until the holder's own run settles it, and lands alone if it takes the turn first.

One waiting draft at a time holds the `next` grant, a second lock beside the turn's
(`next_grant.py`). It starts its batch's CI run stacked on the commit the turn's holder
tests, so the run overlaps the holder's run and merges. It merges nothing under the grant.
It cancels that run and gives the grant up once the holder publishes that its batch is red
or another commit (`batch_ahead._drop_ahead`). Once it holds the turn it keeps that run only while master's tip holds the tree the run was
stacked on, and otherwise cancels the run and stacks again (`batch_ahead._kept`). A landing that
goes on without the turn cancels the run too.

The turn is not a safety gate. A landing that cannot take it within `merge_timeout`, or
cannot reach `TURN_HOST`, goes on without it and merges as a landing without the turn does.

Every landing that merges its PR directly takes the turn. A merge made outside `land.sh` can
still move master under the holder.

A holder whose landing code lags master forms no batch (`batch_members.choose`). When it holds
the turn as a lock on this host, it hands the turn to a landing of the same PR from a fresh checkout
of origin/master instead (`HandOver`). The new landing inherits the locked descriptor through
`fresh.TURN_FD_ENV`, so no other landing takes the turn in between. From then on the turn
ends with the new landing, not with the one that handed it over. A landing that took a turn
over never hands it on, and a turn held over ssh is never handed over.

`LAND_TURN_DIR` moves the lock and the line into a directory on this host, whatever the host,
so a test that runs a whole landing never takes the real turn.
"""

import contextlib
import fcntl
import inspect
import json
import os
import select
import shlex
import subprocess
import threading
from collections.abc import Callable, Generator, Sequence
from typing import IO, NoReturn

from pathlib import Path as _Path

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core import queue_machine, queue_state
from deploy_tools.land_lib.fresh import TURN_FD_ENV
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import Verdict, say
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.serial_lock import (
    LOCK_DIR,
    TURN_DIR_ENV,
    TURN_HOST,
    is_turn_host,
)
from lib.progress import OnChange

LOCK = LOCK_DIR / "homelab-land-turn.lock"


# How long a landing on another host waits for `TURN_HOST` to give up the lock it released.
_SSH_EXIT_S = 10
# DECIDED: 5.0 s, three missed heartbeats free an ssh-held lock (operator, 2026-11-28). A landing
# on another host that stays alive but silent that long (a stopped process, or a network stall
# between the hosts) loses its lock, so a second landing can take the turn. Its ssh session ends
# then too, and the landing reads that before its merge (`SshLock.lost`). The turn is not a
# safety gate: the merge keeps its head-SHA pin and its stale_base check.
HEARTBEAT_S = 5.0


def _lock(path: str) -> int | None:
    """Open the turn's file and lock it without waiting.

    The lock needs only a read-only descriptor, so a landing run by one user can lock a file
    that another user's landing created. It names nothing but `os` and `fcntl`, because
    `_HOLD` and `_POLL` run this source on `TURN_HOST`.

    Returns:
        The locked descriptor, or None while another landing holds the lock.

    Raises:
        OSError: The file can be neither opened nor created, or is a link.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.fchmod(fd, 0o644)  # a umask of 077 would lock every other user out
        except FileExistsError:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if isinstance(exc, BlockingIOError):
            return None
        raise
    return fd


def lock_below(paths: list[str], cap: int) -> int | None:
    """Lock one free file of `paths` while other landings hold fewer than `cap` of them.

    It locks every free file before it counts, so no landing can take one in between, then
    keeps the first and closes the rest. It names nothing but `os` and `_lock`, because
    `_HOLD` runs this source on `TURN_HOST`.

    Returns:
        The locked descriptor, or None while other landings hold `cap` or more of the files.

    Raises:
        OSError: A file can be neither opened nor created.
    """
    fds = []
    try:
        for path in paths:
            fd = _lock(path)
            if fd is not None:
                fds.append(fd)
    except OSError:
        for fd in fds:
            os.close(fd)
        raise
    keep = fds[0] if fds and len(paths) - len(fds) < cap else None
    for fd in fds:
        if fd != keep:
            os.close(fd)
    return keep


# argv: the heartbeat interval in seconds, the cap, then the lock files.
_HOLD = f"""import fcntl, os, select, sys
{inspect.getsource(_lock)}
{inspect.getsource(lock_below)}
fd = lock_below(sys.argv[3:], int(sys.argv[2]))
print("busy" if fd is None else "held", flush=True)
if fd is not None:
    while select.select([0], [], [], 3 * float(sys.argv[1]))[0] and os.read(0, 4096):
        pass
"""

# argv: the heartbeat interval in seconds, the line's directory, the lock file, then the
# stand's operation, PR, head and ticket. It stands, prints the line's reply as one JSON line,
# and locks only once the landing writes `try`, after `queue_machine.schedule` granted it the
# turn. A landing silent for three intervals gets no lock. After the lock it reads its place
# again, because a holder writes `merged` there just before it frees the turn.
_POLL = f"""import fcntl, json, select
{line.OP_SOURCE}
{inspect.getsource(_lock)}
beat, directory, lock, op, pr, head, ticket = sys.argv[1:]
reply = _op(directory, op, pr, head, ticket)
print(json.dumps(reply), flush=True)
said = b""
while not said.endswith(b"\\n") and select.select([0], [], [], 3 * float(beat))[0]:
    byte = os.read(0, 1)
    if not byte:
        break
    said += byte
if said != b"try\\n":
    sys.exit()
fd = _lock(lock)
if fd is None:
    print("busy", flush=True)
    sys.exit()
place = _op(directory, "stand", pr, head, reply.split()[0]).splitlines()[0].split()
print(" ".join(["held", *place[1:]]), flush=True)
while select.select([0], [], [], 3 * float(beat))[0] and os.read(0, 4096):
    pass
"""


class LocalTurn:
    """The turn held as a lock on this host's file; calling it gives the turn up.

    Attributes:
        fd: The locked descriptor. A child process that inherits it holds the same lock.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd

    def __call__(self) -> None:
        # Unlocks before closing: the landing that handed this turn over keeps its copy open.
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


class SshLock:
    """A lock on `TURN_HOST` held through an ssh session; calling it gives the lock up.

    Attributes:
        session: The ssh client process. The lock lasts no longer than it does.
    """

    def __init__(
        self, session: subprocess.Popen[str], release: Callable[[], None]
    ) -> None:
        self.session = session
        self._release = release

    def __call__(self) -> None:
        self._release()

    def lost(self) -> bool:
        """Whether the session has ended, which frees the lock on `TURN_HOST`.

        It ends when `TURN_HOST` reads no heartbeat for three intervals, and when the ssh
        client's keepalives go unanswered for the same time.
        """
        assert self.session.stdin
        return session_ended(self.session.stdin.fileno())


def session_ended(stdin: int) -> bool:
    """Whether the ssh session that reads the pipe `stdin` writes into has ended.

    It reads the pipe, not the ssh process, so a process forked from the one that started the
    session reads it right too. There `Popen.poll` reads every session as ended, because the
    ssh process is not that process's child.
    """
    pipe = select.poll()
    pipe.register(stdin, 0)  # a writer with no reader left reads POLLERR
    return bool(pipe.poll(0))


def lost(release: Callable[[], None] | None) -> bool:
    """Whether `release` gives up a lock held over an ssh session that has since ended."""
    return isinstance(release, SshLock) and release.lost()


class HandOver(Exception):
    """A turn this landing passes to a landing of its PR from a fresh checkout.

    Attributes:
        fd: The turn's locked descriptor, for the new landing to inherit.
    """

    def __init__(self, fd: int, why: str) -> None:
        super().__init__(why)
        self.fd = fd


def try_take(path: _Path = LOCK) -> LocalTurn | None:
    """Take the turn on this host without waiting.

    Returns:
        The call that gives the turn up, or None while another landing holds it.

    Raises:
        OSError: The lock file can be neither opened nor created.
    """
    fd = _lock(str(path))
    return None if fd is None else LocalTurn(fd)


def _adopt() -> LocalTurn | None:
    """The turn a landing handed to this one (`HandOver`), or None when none was."""
    fd = os.environ.pop(TURN_FD_ENV, "")
    if not fd:
        return None
    try:
        fcntl.flock(int(fd), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ValueError) as exc:
        say(f"could not take over the landing turn handed to this landing ({exc})")
        return None
    say("took over the landing turn from the landing that handed it to this checkout")
    return LocalTurn(int(fd))


def hold_over_ssh(
    host: str, script: str, args: Sequence[str]
) -> tuple[str, subprocess.Popen[str], Callable[[], None]]:
    """Run `script` on `host` with `args`, through an ssh session it can outlast a call in.

    The script prints one line, then reads its stdin, which is how a lock it took lasts as
    long as the session.

    Returns:
        The line the script printed, the session, and the call that ends the session.

    Raises:
        OSError: `host` did not answer, or the script printed nothing.
    """
    remote = shlex.join(["python3", "-c", script, *args])
    session = subprocess.Popen(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=3",
            host,
            remote,
        ],  # fmt: skip
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdin, stdout, stderr = session.stdin, session.stdout, session.stderr
    assert stdin and stdout and stderr

    def release() -> None:
        stdin.close()
        try:
            session.wait(_SSH_EXIT_S)
        except subprocess.TimeoutExpired:
            session.kill()
            session.wait()
        stdout.close()
        stderr.close()

    answer = stdout.readline().strip()
    if not answer:
        why = stderr.read().strip().splitlines()
        release()
        raise OSError(f"ssh {host}: {why[-1] if why else 'no answer'}")
    return answer, session, release


def start_heartbeat(stdin: IO[str], beat: float) -> Callable[[], None]:
    """Write a blank line into `stdin` at once and every `beat` seconds after, from a thread.

    The thread ends when the pipe breaks or the call this returns is made. A process forked
    from this one inherits no thread, so it keeps a lock held over ssh only by starting its
    own heartbeat on the descriptor it inherits.

    Returns:
        The call that stops the heartbeat. It returns once the thread has ended, so `stdin`
        can be closed after it, and a fork made after it copies no thread.
    """
    stop = threading.Event()

    def beats() -> None:
        while True:
            try:
                # Unbuffered: a line left in the buffer by a broken pipe would raise again
                # from `stdin.close()`.
                os.write(stdin.fileno(), b"\n")
            except OSError, ValueError:
                return
            if stop.wait(beat):
                return

    thread = threading.Thread(target=beats, daemon=True)
    thread.start()

    def end() -> None:
        stop.set()
        thread.join()

    return end


def try_take_over_ssh(
    paths: Sequence[_Path],
    cap: int = 1,
    host: str = TURN_HOST,
    beat: float = HEARTBEAT_S,
) -> SshLock | None:
    """`lock_below(paths, cap)` on `host` without waiting, through an ssh session.

    The session holds the lock until the call it returns closes it, or until `host` reads no
    heartbeat for three `beat` intervals. A thread of this process writes the heartbeat, so a
    process forked from this one does not keep the lock. The landing slots (`slots.py`) take
    it; the turn is tried in the session of the poll's stand instead (`_OneSession`).

    Args:
        beat: the seconds between heartbeats; a test shortens it.

    Returns:
        The lock, or None while other landings hold `cap` of the files.

    Raises:
        OSError: `host` did not answer, or could not open a lock file.
    """
    answer, session, end = hold_over_ssh(
        host, _HOLD, [str(beat), str(cap), *map(str, paths)]
    )
    if answer == "held":
        assert session.stdin
        stop = start_heartbeat(session.stdin, beat)

        def release() -> None:
            stop()
            end()

        return SshLock(session, release)
    end()
    if answer == "busy":
        return None
    raise OSError(f"ssh {host}: answered {answer!r}")


class _SeparateCalls:
    """A poll that stands in the line and tries the lock as separate calls.

    A landing that reaches the lock on this host polls this way, as does one whose tools
    fake the turn.
    """

    def __init__(
        self, place: line.Place, try_turn: Callable[[], Callable[[], None] | None]
    ) -> None:
        self._place, self._try = place, try_turn

    def stand(self, head: str) -> tuple[line.Answer, tuple[queue_state.Place, ...]]:
        return self._place.stand(head)

    def take(self) -> tuple[Callable[[], None] | None, line.Answer]:
        release = self._try()
        return release, self._place.answer() if release else line.Answer()

    def close(self) -> None:
        pass


class _OneSession:
    """A poll whose stand in the line and try of the lock share one ssh session to the turn host.

    `stand` opens the session and leaves it waiting, `take` tries the lock in it, and
    `close` ends it untried. A stand closes any session the poll before it left open. A stand
    that fails leaves the place waiting without the line, as any failed line does, and
    `take` then tries the lock in a session of its own.

    Args:
        host, directory, lock, beat: The turn host, the line's directory there, the turn's
            lock file there, and the seconds between heartbeats; a test moves them.
    """

    def __init__(
        self,
        place: line.Place,
        host: str = TURN_HOST,
        directory: _Path = line.DIR,
        lock: _Path = LOCK,
        beat: float = HEARTBEAT_S,
    ) -> None:
        self._place, self._host, self._lock, self._beat = place, host, lock, beat
        self._args = [str(beat), str(directory), str(lock)]
        self._open: tuple[subprocess.Popen[str], Callable[[], None]] | None = None

    def _run(self, op: str, *args: str) -> str:
        self.close()
        try:
            answer, session, end = hold_over_ssh(
                self._host, _POLL, [*self._args, op, *args]
            )
            self._open = session, end
            try:
                reply = json.loads(answer)
            except ValueError:
                reply = None
            if not isinstance(reply, str):
                raise OSError(f"ssh {self._host}: answered {answer!r}")
        except OSError:
            self.close()
            raise
        return reply

    def stand(self, head: str) -> tuple[line.Answer, tuple[queue_state.Place, ...]]:
        """`line.Place.stand` in a session that stays open for `take`."""
        return self._place.stand(head, through=self._run)

    def take(self) -> tuple[SshLock | None, line.Answer]:
        """Try the lock in the session the stand opened, and end it unless the lock is held.

        A poll whose stand opened no session, because the line failed, tries the lock in a
        session of its own and reads no answer.

        Returns:
            The lock, or None while another landing holds it; and what the holder of the
            turn answered this landing's place, read once the lock was held.

        Raises:
            OSError: The turn host did not answer the try, or could not open the lock file.
        """
        if self._open is None:
            lock = try_take_over_ssh([self._lock], 1, self._host, self._beat)
            return lock, line.Answer()
        session, end = self._open
        self._open = None
        stdin, stdout = session.stdin, session.stdout
        assert stdin and stdout
        try:
            stdin.write("try\n")
            stdin.flush()
        except OSError:
            pass  # the session ended, which the empty answer below reports
        said = stdout.readline().split()
        if said[:1] == ["held"]:
            stop = start_heartbeat(stdin, self._beat)

            def release() -> None:
                stop()
                end()

            return SshLock(session, release), line.Answer.read(said[1:])
        end()
        if said == ["busy"]:
            return None, line.Answer()
        raise OSError(
            f"ssh {self._host}: answered {' '.join(said)!r} to a try of the lock"
        )

    def close(self) -> None:
        if self._open:
            self._open[1]()
            self._open = None


def _taker(hostname: str) -> Callable[[], Callable[[], None] | None] | None:
    """The call that takes the turn from the host named `hostname`, or None over ssh.

    A landing that reaches the turn over ssh tries it in its stand's session (`_OneSession`).
    """
    moved = os.environ.get(TURN_DIR_ENV)
    if moved:
        return lambda: try_take(_Path(moved) / LOCK.name)
    return try_take if is_turn_host(hostname) else None


def _poll(ln: Landing, place: line.Place) -> _SeparateCalls | _OneSession:
    """How `ln`'s landing stands at `place` and tries the turn on each poll of its wait."""
    try_turn = ln.tools.try_turn or _taker(ln.tools.hostname())
    return _SeparateCalls(place, try_turn) if try_turn else _OneSession(place)


def line_of(ln: Landing) -> line.Line:
    """The line for the turn, as `ln`'s landing reaches it."""
    return ln.tools.line or line.at_turn_host(ln.tools.hostname())


def waiting(ln: Landing) -> list[queue_state.Place]:
    """The place of each draft standing in the line, with its ticket, but `ln`'s own PR.

    Raises:
        OSError: The line cannot be read.
    """
    rows = line_of(ln)("waiting", str(line.FRESH_S)).splitlines()
    return [
        queue_state.Place(pr, head, int(ticket))
        for pr, head, ticket in (row.split() for row in rows)
        if pr != ln.opts.pr
    ]


def _conflicts(ln: Landing) -> NoReturn:
    ln.die(
        f"the landing that holds the turn found PR #{ln.opts.pr}'s head conflicts with "
        "master — rebase it, push, then re-run this",
        1,
        Verdict.MERGE_CONFLICT,
    )


def _merged_by_holder(ln: Landing, answer: line.Answer) -> None:
    """Record that the holder of the turn merged this landing's PR with its batch."""
    say(f"the landing that holds the turn merged PR #{ln.opts.pr} with its own")
    ln.ledger.batched = answer.batch_s
    ln.transitions.enter(State.MERGED)


def _lands_alone(ln: Landing) -> None:
    say(f"a batch that tested PR #{ln.opts.pr} was not green; it lands alone")
    ln.lands_alone = True


def _wait(
    ln: Landing, place: line.Place, draft: str
) -> tuple[Callable[[], None] | None, int]:
    """Poll for the turn for up to `merge_timeout`, standing in the line at `place`.

    Each poll stands first, which refreshes the place and reads the other tickets, and tries
    the lock only when `queue_machine.schedule` grants the turn. Off the turn host, the stand
    and the try are one ssh session (`_OneSession`), so every poll runs one ssh command; a
    place whose holder answers `alone` stands again with no head. A poll that leaves a draft
    waiting asks for the `next` grant (`ln.start_ahead`), under which the landing starts its
    batch's run on the tip the holder tests, and enters Ahead once that run has started. A
    later poll asks again, and goes back to Queued when the run stands for nothing and no
    new run starts. A poll that leaves the draft with no grant writes why as the state
    record's `reason`. Each poll with a draft first lets `ln.refuse_before_turn` end the
    landing `merge-conflict`, for a head that conflict found under the grant has reached
    master. The grant ends with this wait. The first such poll for a draft head on
    `TURN_HOST` also starts that head's host test run, which only logs (`host_tests.py`).
    Each poll adds its seconds
    to `ln.ledger.turn_wait` as it passes, so a landing that ends during the wait, or after
    it, still records the wait.

    Args:
        place: This landing's place, which keeps its ticket from one wait to the next.
        draft: The head of a draft that has had no CI run, or "" for any other head.

    Returns:
        The call that gives the turn up, or None when the landing goes on without it, and the
        seconds the wait took.
    """
    o = ln.opts
    poll = _poll(ln, place)
    waiting = OnChange(say)
    waited = 0
    before = ln.ledger.turn_wait = ln.ledger.turn_wait or 0
    ln.transitions.enter(State.QUEUED, draft=bool(draft))
    try:
        while True:
            # Before the stand: the ssh session it opens waits only 3 heartbeats to try.
            ln.refuse_before_turn(draft)
            answer, others = poll.stand(draft)
            if answer.word == line.MERGED:
                _merged_by_holder(ln, answer)
                return None, waited
            if answer.word == line.CONFLICT:
                _conflicts(ln)
            if answer.word == line.ALONE:
                _lands_alone(ln)
                draft = ""
                _, others = poll.stand(draft)
            me = queue_state.Place(o.pr, draft, place.ticket)
            first = queue_machine.schedule(
                queue_state.QueueState(me, queue_state.Asks.TURN, tuple(others))
            )
            release = None
            try:
                if first:
                    release, answer = poll.take()
                else:
                    poll.close()
            except OSError as exc:
                say(
                    f"could not open the landing turn's lock ({exc}); going on without a "
                    "turn"
                )
                ln.transitions.enter(State.NO_TURN)
                return None, waited
            if release:
                # `answer` is read after the lock: the holder may have answered after this
                # poll's stand, and frees the turn just after writing `merged`.
                if answer.word in (line.MERGED, line.CONFLICT):
                    release()
                    if answer.word == line.CONFLICT:
                        _conflicts(ln)
                    _merged_by_holder(ln, answer)
                    return None, waited
                # `split`: the batch's holder stepped out of the turn before its own run decided.
                if answer.word in (line.ALONE, line.SPLIT):
                    _lands_alone(ln)
                say(f"took the landing turn after {waited}s", at=ln.tools.now())
                ln.transitions.enter(State.HOLDING)
                return release, waited
            if waited >= o.merge_timeout:
                say(
                    f"waited {waited}s for the landing turn, reaching "
                    f"merge_timeout={o.merge_timeout}s; going on without a turn"
                )
                ln.transitions.enter(State.NO_TURN)
                return None, waited
            if (
                draft
                and draft != ln.host_tests_head
                and is_turn_host(ln.tools.hostname())
            ):
                ln.host_tests_head = draft
                ln.tools.host_tests(o.pr, draft, o.primary)
            if draft and ln.start_ahead:
                ln.give_up_next, no_next = ln.start_ahead(me, others)
                ahead = ln.give_up_next and ln.ahead_run
                ln.transitions.enter(State.AHEAD if ahead else State.QUEUED, no_next)
            waiting(
                "waiting for the landing turn: "
                + (
                    "another landing is between its CI run and its merge"
                    if first
                    else "a landing that asked for it before this one goes first"
                )
                + " (`probe.py landing` lists the landings in flight)"
            )
            ln.tools.sleep(o.merge_poll)
            waited += o.merge_poll
            ln.ledger.turn_wait = before + waited
    finally:
        poll.close()
        # The `next` grant ends with the wait, so the landing that holds it merges nothing.
        if ln.give_up_next:
            ln.give_up_next()
            ln.give_up_next = None
        place.leave()


@contextlib.contextmanager
def held(ln: Landing) -> Generator[Callable[[str], tuple[bool, int]]]:
    """Offer the landing turn to the merge wait, and give it up however that wait ends.

    Yields:
        The call that takes the turn. Its argument is the head of a draft that has had no CI
        run, which stands in the line during the wait, or "" for any other head. It waits for
        up to `merge_timeout` and returns whether this landing holds the turn and the seconds
        that call waited. It asks once: a later call answers at once with what the first one
        got, until `ln.give_back_turn` gives the turn up and the next call asks again.
        `ln.give_back_turn` and `ln.step_out_of_turn` are set only while this landing holds
        the turn, and `ln.turn_lost` reads whether the turn it holds over ssh has ended. A
        step out of the turn asks again with `ln.line_head`, so a draft keeps its head in
        the line, unless the landing lands alone. Every ask writes the ticket the first one
        took, so the landing keeps its order through every wait out of the turn.

    Raises:
        HandOver: from `ln.hand_over_turn`, which leaves the turn locked for the caller.
    """
    release: Callable[[], None] | None = _adopt()
    asked = adopted = release is not None
    place = line.Place(line_of(ln), ln.opts.pr, say)

    def offer() -> None:
        ln.give_back_turn, ln.step_out_of_turn = (
            (give_back, step_out) if release else (None, None)
        )

    def take(draft: str) -> tuple[bool, int]:
        nonlocal release, asked
        ln.line_head = draft
        if asked:
            return release is not None, 0
        asked = True
        release, waited = _wait(ln, place, draft)
        offer()
        return release is not None, waited

    def give_back() -> None:
        nonlocal release, asked
        if release:
            release()
        release, asked = None, False
        offer()

    def step_out[T](wait: Callable[[], T], reason: str) -> T:
        give_back()
        say(f"gave the landing turn back {reason}", at=ln.tools.now())
        ln.transitions.enter(State.YIELDED, reason)
        got = wait()
        take("" if ln.lands_alone else ln.line_head)
        ln.turn_interrupted = True
        return got

    def hand_over(why: str) -> None:
        if adopted or ln.opts.policy_active or not isinstance(release, LocalTurn):
            return
        raise HandOver(release.fd, why)

    offer()
    ln.hand_over_turn = hand_over
    ln.turn_lost = lambda: lost(release)
    try:
        yield take
    except HandOver:
        release = None
        raise
    finally:
        ln.give_back_turn = ln.step_out_of_turn = ln.hand_over_turn = None
        ln.turn_lost = lambda: False
        if release:
            release()
