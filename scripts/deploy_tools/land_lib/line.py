"""The line for the landing turn: the landings that wait for it, each in the order it asked.

Every landing that waits for the turn holds a place: one file per PR on `turn.TURN_HOST`. The
place holds the landing's ticket, the time on the turn host's clock when the landing first
asked for the turn. A landing writes the same ticket back each time it stands again, after a
step out of the turn too, so it keeps its order. As it stands it reads the other fresh
tickets, and `queue_machine.schedule` defers it to one that ranks first. A place that a
landing on older code wrote holds no ticket and reads as older than every ticket.

A bulk landing's place also holds `@bulk` after its ticket (`lane.py`), and ranks behind the
single-task places that asked soon after it (`queue_machine.order`). A reader takes the first
`@` word as the ticket, so a landing on older code reads the ticket and ignores the lane.

A landing that waits with a draft that has had no CI run also names the head it would test.
The landing that holds the turn can then test those heads with its own, stacked in one CI run,
and merge them (`docs/deploy/ci/ci-throughput.md`, slice B3). It writes what became of a PR into that
PR's file, and the landing that stands there reads it on its next poll (`Answer`). A place with no draft
names `NO_HEAD`, and no holder stacks it.

A place counts while its landing keeps it fresh, once every merge poll. A landing that dies
stops, so its place goes stale, nobody acts on it, and the next read of the line removes it.

A landing stacks and answers only the places its own user wrote, where the user is the one on
the turn's host: for a landing on another host, the user its ssh logs in as. It reads every
user's tickets, because both users' landings take the same turn. Every place is written by
renaming a file over it, and the directory is sticky, as /tmp is, so no user but the one that
created the directory can replace another's place. A place some other user left for the same
PR therefore closes the line to that landing.

The line is not a safety gate. A landing that cannot use it waits for the turn without it.

The directory also holds the holder's record, `tip.<uid>`: the commit the landing that holds
the turn tests, and the PRs whose merges make that commit's tree. The landing that holds the
`next` grant stacks its batch on that commit (`next_grant.py`). Each user's landings write
their own file, because the sticky bit refuses a rename over another user's, and a reader
takes the newest.

The directory also holds the count of CI jobs in flight, `jobs.<uid>`, which the landing that
asks for the `next` grant last read from GitHub (`next_grant.jobs_in_flight`). Each user's
landings write their own file. The file's mtime, on the turn host's clock, is when the count
was read, and a reader takes the newest.

The directory also holds a waiting draft's conflict record, `<pr>.<uid>.conflict`: the
commit the holder published and the draft's head, which does not merge onto it, as the
draft's landing found under the `next` grant (`batch_ahead.start_ahead`). Every user's stand
reads it beside the place, for that head only, so a younger draft may take the grant past it
(`queue_machine._next`). Leaving the line removes it.

The directory also holds each landing's state record (`transitions.py`), `<pr>.<uid>.state`,
written through the same operations and the same ssh session as a place. The uid in the name
keeps a landing from ever replacing another user's record, which the sticky bit refuses. Each
write of a record removes this user's records untouched for `RECORD_KEPT_S`, because the sticky
bit keeps every other user, the deploy UI's reader included, from removing them.
"""

import inspect
import os
import shlex
import stat
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from deploy_tools.land_lib.core import queue_state
from deploy_tools.land_lib.serial_lock import TURN_DIR_ENV, TURN_HOST, is_turn_host

# Beside the turn's lock file, on the same tmpfs.
DIR = Path("/run/lock/homelab-land-line")
# A landing that polls slower than four merge polls at 30 seconds reads as gone and lands alone.
FRESH_S = 120
# What the holder of the turn writes into a place once it has merged that PR.
MERGED = "merged"
ALONE = "alone"
SPLIT = "split"
# The holder found the PR's head conflicts with master, so its landing ends `merge-conflict`.
CONFLICT = "conflict"
# The head a place names when its landing has no draft to stack.
NO_HEAD = "-"
# The word that marks a bulk landing's place, in the place and in each reply that lists it.
BULK = "@bulk"
# A state record untouched this long is a landing that ended or died, and no reader shows it.
RECORD_KEPT_S = 24 * 3600
_SSH_TIMEOUT_S = 30

# One operation on the line, by name: its arguments as strings, its result as text.
type Line = Callable[..., str]


@dataclass(frozen=True)
class Answer:
    """What the holder of the turn wrote into a landing's place.

    Attributes:
        word: `MERGED`, `ALONE`, `SPLIT` or `CONFLICT`; "" for no answer.
        batch_s: Beside `MERGED`, the seconds from the start of the batch run that tested the
            place's head to its merge. None when the holder wrote none, as older code did.
    """

    word: str = ""
    batch_s: int | None = None

    @classmethod
    def read(cls, words: Sequence[str]) -> "Answer":
        """The answer whose words a `stand` reply's first line holds after its ticket."""
        word, *after = list(words) or [""]
        seconds = after[0] if after else ""
        return cls(
            word, int(seconds) if seconds.isascii() and seconds.isdigit() else None
        )

    def words(self) -> tuple[str, ...]:
        """The words the `answer` operation writes into the place for this answer."""
        return (self.word, *(() if self.batch_s is None else (str(self.batch_s),)))


def _op(directory: str, op: str, *args: str) -> str:
    """Run one operation on the line kept in `directory`.

    It names nothing but `os`, `stat`, `time`, `FRESH_S`, `NO_HEAD`, `BULK` and
    `RECORD_KEPT_S`, and uses no syntax newer than
    Python 3.10, because `over_ssh` and `turn._POLL` run this source under the turn host's
    own `python3`.

    A place holds its head, then `@<ticket>` when its landing has a ticket, then `@bulk` for
    a bulk landing, then the answer, if any, then the words the holder wrote after it.

    - `join <pr> <head> <ticket> [@bulk]` writes the PR's place anew, with no answer. An
      empty ticket is replaced by the turn host's clock, in nanoseconds. `@bulk` marks the
      place as a bulk landing's.
    - `stand <pr> <head> <ticket> [@bulk]` refreshes the place. A place that is missing, or
      names another head or ticket, is written anew.
    - Both return `<ticket> <answer>` on the first line, the answer's later words after it,
      then a `<pr> <ticket> [@bulk]` line for each
      other PR's place, of any user, that is fresh within `FRESH_S` and whose landing still
      waits. A place with no ticket reads as ticket 0, and one whose ticket is not a number is
      left out, here and in `waiting`. The last word on that line, when it is not `@bulk`,
      is the commit `conflict` recorded for the head the place names.
    - `leave <pr>` removes the place, and this user's `conflict` record for the PR.
    - `conflict <pr> <head> <sha>` replaces this user's record for the PR,
      `<pr>.<uid>.conflict`, with the commit `sha` that `head` does not merge onto.
    - `waiting <fresh_s>` returns a `<pr> <head> <ticket> [@bulk]` line for each draft's
      place of this user that is fresh and has no answer, and removes this user's stale
      places.
    - `answer <pr> <head> <what>...` writes the words `what` into the place, if it still
      names `head` and holds no answer yet or `split`. An empty `what` leaves the place
      unanswered. The place keeps its ticket and its lane.
    - `record <pr> <text>` replaces this user's state record for the PR, `<pr>.<uid>.state`,
      with `text`, and removes this user's other records last written more than
      `RECORD_KEPT_S` ago.
    - `publish <pr> <sha> <pr>...` replaces this user's holder record, `tip.<uid>`, with its
      arguments: the PR whose landing holds the turn, the commit it tests, and the PRs whose
      merges make that commit's tree. `NO_HEAD` for the commit, with no PR after it, says the
      holder tests none. `next_grant.py` owns the other words it may write in place of the
      commit.
    - `tip` returns the newest holder record of any user, as `publish` wrote it.
    - `jobs <count>` replaces this user's count of the CI jobs in flight, `jobs.<uid>`.

    Raises:
        ValueError: The PR is not a number, or the operation has no such name.
        OSError: The directory or a place cannot be written.
    """
    ops = (
        "join",
        "stand",
        "leave",
        "waiting",
        "answer",
        "record",
        "publish",
        "tip",
        "jobs",
        "conflict",
    )
    if op not in ops:
        raise ValueError(f"no such operation on the line: {op}")

    def number(text: str) -> bool:
        """Whether `text` is a number `int()` reads; `str.isdigit` also passes digits it refuses."""
        return text.isascii() and text.isdigit()

    if op not in ("waiting", "tip") and not number(args[0]):
        raise ValueError(f"not a pull request number: {args[0]}")
    try:
        os.mkdir(directory)
        os.chmod(directory, 0o1777)  # a umask would otherwise keep other users out
    except FileExistsError:
        pass

    def words(name: str, anyone: bool = False) -> list[str]:
        """The words of the place `name`; none when it is not this user's, unless `anyone`.

        Any user can leave a file at a place's name, so a link, a FIFO or anything else
        that is not a regular file holds none, and the read neither follows nor blocks.
        """
        try:
            fd = os.open(
                f"{directory}/{name}", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            with open(fd, encoding="utf-8", errors="replace") as handle:
                status = os.fstat(fd)
                if not stat.S_ISREG(status.st_mode):
                    return []
                if not anyone and status.st_uid != os.getuid():
                    return []
                return handle.read().split()
        except OSError:
            return []

    def parse(place: list[str]) -> tuple[str, str, str, list[str]]:
        """A place's head, ticket and answer, each "" when it holds none, and the words after the answer."""
        tickets = [w[1:] for w in place[1:] if w.startswith("@")]
        answers = [w for w in place[1:] if not w.startswith("@")]
        head, ticket = (place or [""])[0], (tickets or [""])[0]
        return head, ticket, (answers or [""])[0], answers[1:]

    def lane_of(place: list[str]) -> list[str]:
        return [BULK] if BULK in place[1:] else []

    def tickets(pr: str, ticket: str, answer: str) -> str:
        rows = [f"{ticket} {answer}".rstrip()]
        oldest = time.time() - FRESH_S
        names = sorted(os.listdir(directory))
        conflicts = {}
        for name in names:
            if name.endswith(".conflict"):
                said = words(name, anyone=True)
                if len(said) == 2:
                    conflicts[(name.partition(".")[0], said[1])] = said[0]
        for name in names:
            if not number(name) or name == pr:
                continue
            try:
                if os.lstat(f"{directory}/{name}").st_mtime < oldest:
                    continue
            except OSError:
                continue
            place = words(name, anyone=True)
            head, theirs, said, _ = parse(place)
            if not place or said in ("merged", "conflict"):
                continue
            if not theirs or number(theirs):
                on = conflicts.get((name, head), "")
                row = [name, theirs or "0", *lane_of(place), on]
                rows.append(" ".join(row).rstrip())
        return "\n".join(rows)

    def replace(name: str, text: str) -> None:
        # A reader never finds a half-written file, and a link at its name is replaced, not
        # followed. Every user reads every place's ticket, whatever the writer's umask.
        scratch = f"{directory}/.{name}.{os.getpid()}"
        with open(scratch, "x", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(text)
        os.replace(scratch, f"{directory}/{name}")

    def write(pr: str, *place: str) -> None:
        replace(pr, " ".join(place) + "\n")

    if op == "record":
        replace(f"{args[0]}.{os.getuid()}.state", args[1])
        oldest = time.time() - RECORD_KEPT_S
        for name in os.listdir(directory):
            pr, _, rest = name.partition(".")
            if not number(pr) or rest != f"{os.getuid()}.state":
                continue
            try:
                status = os.lstat(f"{directory}/{name}")
                if status.st_uid == os.getuid() and status.st_mtime < oldest:
                    os.unlink(f"{directory}/{name}")
            except OSError:
                # Another landing of this user removed it first.
                continue
        return ""
    if op == "publish":
        replace(f"tip.{os.getuid()}", " ".join(args) + "\n")
        return ""
    if op == "jobs":
        replace(f"jobs.{os.getuid()}", f"{args[0]}\n")
        return ""
    if op == "conflict":
        replace(f"{args[0]}.{os.getuid()}.conflict", f"{args[2]} {args[1]}\n")
        return ""
    if op == "tip":
        newest, found = -1, ""
        for name in os.listdir(directory):
            if not (name.startswith("tip.") and number(name[4:])):
                continue
            try:
                written = os.lstat(f"{directory}/{name}").st_mtime_ns
            except OSError:
                continue
            if written > newest:
                newest, found = written, " ".join(words(name, anyone=True))
        return found
    if op in ("join", "stand"):
        pr, head, ticket, *lane = args
        ticket = ticket or str(time.time_ns())
        held, kept, answer, after = parse(words(pr))
        if op == "join" or (held, kept) != (head, ticket):
            write(pr, head, f"@{ticket}", *lane_of([head, *lane]))
            answer, after = "", []
        else:
            os.utime(f"{directory}/{pr}")
        return tickets(pr, ticket, " ".join([answer, *after]))
    if op == "leave":
        if words(args[0]):
            os.unlink(f"{directory}/{args[0]}")
        try:
            os.unlink(f"{directory}/{args[0]}.{os.getuid()}.conflict")
        except FileNotFoundError:
            pass
        return ""
    if op == "waiting":
        oldest = time.time() - float(args[0])
        found = []
        for name in sorted(os.listdir(directory)):
            try:
                status = os.lstat(f"{directory}/{name}")
                if not number(name) or status.st_uid != os.getuid():
                    continue
                if status.st_mtime < oldest:
                    os.unlink(f"{directory}/{name}")
                    continue
            except OSError:
                # A landing left the line between the listing and this read.
                continue
            place = words(name)
            head, ticket, answer, _ = parse(place)
            if (
                head not in ("", NO_HEAD)
                and not answer
                and (not ticket or number(ticket))
            ):
                found.append(" ".join([name, head, ticket or "0", *lane_of(place)]))
        return "\n".join(found)
    pr, head, *what = args
    place = words(pr)
    held, ticket, answer, _ = parse(place)
    if held == head and answer in ("", "split"):
        marks = [f"@{ticket}"] if ticket else []
        write(pr, head, *marks, *lane_of(place), *(w for w in what if w))
    return ""


def here(directory: Path = DIR) -> Line:
    """The line on this host."""
    return lambda op, *args: _op(str(directory), op, *args)


def at_turn_host(hostname: str, directory: Path = DIR) -> Line:
    """The line for the turn, as the host named `hostname` reaches it.

    `TURN_DIR_ENV` moves it into a directory on this host, whatever the host.
    """
    moved = os.environ.get(TURN_DIR_ENV)
    if moved:
        return here(Path(moved) / directory.name)
    if is_turn_host(hostname):
        return here(directory)
    return over_ssh(TURN_HOST, directory)


# `_op` and the names it reads, for a script that runs it on `TURN_HOST` (`turn._POLL` too).
OP_SOURCE = f"""import os, stat, sys, time
FRESH_S = {FRESH_S}
NO_HEAD = {NO_HEAD!r}
BULK = {BULK!r}
RECORD_KEPT_S = {RECORD_KEPT_S}
{inspect.getsource(_op)}
"""
_REMOTE = f"""{OP_SOURCE}
print(_op(*sys.argv[1:]))
"""


def over_ssh(host: str, directory: Path = DIR) -> Line:
    """The line on `host`, one ssh command for each operation.

    Raises:
        OSError: `host` did not answer, or the operation failed there.
    """

    def run(op: str, *args: str) -> str:
        words = ("python3", "-c", _REMOTE, str(directory), op, *args)
        try:
            done = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=10",
                    host,
                    " ".join(shlex.quote(word) for word in words),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_SSH_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"ssh {host}: no answer in {_SSH_TIMEOUT_S}s") from exc
        if done.returncode != 0:
            why = done.stderr.strip().splitlines()
            raise OSError(f"ssh {host}: {why[-1] if why else 'no answer'}")
        return done.stdout.strip()

    return run


def waiting(line: Line, pr: str) -> list[queue_state.Place]:
    """The place of each draft standing in `line`, with its ticket and lane, but `pr`'s own.

    Raises:
        OSError: The line cannot be read.
    """
    rows = line("waiting", str(FRESH_S)).splitlines()
    return [
        queue_state.Place(theirs, head, int(ticket), bulk=lane == [BULK])
        for theirs, head, ticket, *lane in (row.split() for row in rows)
        if theirs != pr
    ]


class Place:
    """One landing's place in the line, and the ticket it keeps for as long as it lives.

    The first stand takes a ticket from the turn host's clock, and decides the place's lane.
    Every later one, after a leave too, writes the same ticket and lane back. A line that
    fails leaves the place doing nothing and reading no other ticket until the leave that
    ends the wait, and the next wait tries the line again.

    Args:
        bulk: Decides, once, whether the landing stands in the bulk lane (`lane.py`).

    Attributes:
        ticket: The ticket the turn host gave this landing, or 0 before its first stand.
    """

    def __init__(
        self,
        line: Line | None,
        pr: str,
        say: Callable[[str], None],
        bulk: Callable[[], bool] = lambda: False,
    ) -> None:
        self._line = self._reach = line
        self._pr, self._say = pr, say
        self.ticket = 0
        self._head: str | None = None
        self._decide_bulk = bulk
        self._bulk: bool | None = None

    def at(self, head: str) -> queue_state.Place:
        """This landing's place as `queue_machine.schedule` reads it, standing with `head`."""
        return queue_state.Place(self._pr, head, self.ticket, bulk=bool(self._bulk))

    def _run(self, op: str, *args: str, through: Line | None = None) -> str:
        if self._line is None:
            return ""
        try:
            return (through or self._line)(op, *args)
        except (OSError, ValueError) as exc:
            self._say(
                f"could not use the line for the landing turn ({exc}); waiting for the "
                "turn without it"
            )
            self._line = None
            return ""

    def stand(
        self, head: str, through: Line | None = None
    ) -> tuple[Answer, tuple[queue_state.Place, ...]]:
        """Take the place with `head`, or refresh it, and read the line.

        A stand with a head other than the last one's starts the place anew, so an answer
        left for an earlier landing of the same head, or for the old head, is never read as
        this one's.

        Args:
            head: The draft's head a holder may stack, or "" for a landing with none.
            through: What runs this one stand in place of the line, as the line would: the
                ssh session that goes on to try the turn's lock (`turn._OneSession`). A
                failure in it fails the line as a failure of the line does.

        Returns:
            What the holder of the turn answered, and the other PRs' fresh places, each with
            its ticket, its lane and the commit its conflict record names for its head.
        """
        op = "stand" if self._head == head else "join"
        self._head = head
        if self._bulk is None:
            self._bulk = self._decide_bulk()
        lane = [BULK] if self._bulk else []
        reply = self._run(
            op,
            self._pr,
            head or NO_HEAD,
            str(self.ticket or ""),
            *lane,
            through=through,
        )
        if not reply:
            return Answer(), ()
        first, *rows = (row.split() for row in reply.splitlines())
        self.ticket = int(first[0])
        others = tuple(
            queue_state.Place(
                pr,
                ticket=int(t),
                conflicts_on=" ".join(w for w in rest if w != BULK),
                bulk=BULK in rest,
            )
            for pr, t, *rest in rows
        )
        return Answer.read(first[1:]), others

    def answer(self) -> Answer:
        """What the holder of the turn answered this landing's place."""
        return self.stand(self._head)[0] if self._head is not None else Answer()

    def leave(self) -> None:
        """Give the place up, keeping the ticket for the next stand and trying a failed line again."""
        if self._head is not None:
            self._head = None
            self._run("leave", self._pr)
        self._line = self._reach
