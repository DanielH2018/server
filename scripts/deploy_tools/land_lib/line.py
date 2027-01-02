"""The line for the landing turn: the landings that wait for it, each in the order it asked.

Every landing that waits for the turn holds a place: one file per PR. The place holds the
landing's ticket, the time when the landing first asked for the turn. A landing writes the same ticket back each time it stands again, after a
step out of the turn too, so it keeps its order. As it stands it reads the other fresh
tickets, and `queue_machine.schedule` defers it to one that ranks first.

A bulk landing's place also holds `@bulk` after its ticket (`lane.py`), and ranks behind the
single-task places that asked soon after it (`queue_machine.order`).

A landing that waits with a draft that has had no CI run also names the head it would test.
The landing that holds the turn can then test those heads with its own, stacked in one CI run,
and merge them (`docs/deploy/ci/ci-throughput.md`, *How a batch forms and merges*). It writes
what became of a PR into that PR's file, and the landing that stands there reads it on its
next poll (`Answer`). A place with no draft names `NO_HEAD`, and no holder stacks it.

A place counts while its landing keeps it fresh, once every merge poll. A landing that dies
stops, so its place goes stale, nobody acts on it, and the next read of the line removes it.

A landing stacks and answers only the places its own user wrote. It reads every user's
tickets, because both users' landings take the same turn. Every place is written by
renaming a file over it, and the directory is sticky, as /tmp is, so no user but the one that
created the directory can replace another's place. A place some other user left for the same
PR therefore closes the line to that landing.

The line is not a safety gate. A landing that cannot use it waits for the turn without it.

The directory also holds the holder's record, `tip.<uid>`: the commit the batch of the landing
that holds the turn tests, and the batch's PRs (`batch_stack.publish`). `land_status.py` reads
it. Each user's landings write their own file, because the sticky bit refuses a rename over
another user's, and the reader takes the newest.

The directory also holds each landing's state record (`transitions.py`), `<pr>.<uid>.state`,
written by a rename as a place is. The uid in the name keeps a landing from
ever replacing another user's record, which the sticky bit refuses. Each
write of a record removes this user's records untouched for `RECORD_KEPT_S`, because the sticky
bit keeps every other user, the deploy UI's reader included, from removing them.
"""

import os
import stat
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from deploy_tools.land_lib.core import queue_state
from deploy_tools.land_lib.lock_files import lock_dir

# The line's directory, beside the turn's lock file.
DIR_NAME = "homelab-land-line"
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
# The word that marks a bulk landing's place.
BULK = "@bulk"
# A state record untouched this long is a landing that ended or died, and no reader shows it.
RECORD_KEPT_S = 24 * 3600
# A place and a holder's record are a few words; a longer file is neither.
_MAX_BYTES = 64 * 1024


def _number(text: str) -> bool:
    """Whether `text` is a number `int()` reads; `str.isdigit` also passes digits it refuses."""
    return text.isascii() and text.isdigit()


@dataclass(frozen=True)
class Answer:
    """What the holder of the turn wrote into a landing's place.

    Attributes:
        word: `MERGED`, `ALONE`, `SPLIT` or `CONFLICT`; "" for no answer.
        batch_s: Beside `MERGED`, the seconds from the start of the batch run that tested the
            place's head to its merge. None when the holder wrote none.
    """

    word: str = ""
    batch_s: int | None = None


class Standing(NamedTuple):
    """What a landing reads as it stands in the line.

    Attributes:
        ticket: The ticket its place holds.
        answer: What the holder of the turn answered it.
        others: Each other PR's place, of any user, that is fresh within `FRESH_S` and whose
            landing still waits, with its ticket and its lane.
    """

    ticket: int
    answer: Answer = Answer()
    others: tuple[queue_state.Place, ...] = ()


@dataclass(frozen=True)
class _Entry:
    """The text of one place: its head, `@<ticket>`, `@bulk` in the bulk lane, then the answer.

    A landing on an older checkout reads and writes the same words, so their order is kept.

    Attributes:
        ticket: 0 when the text holds none, or one that is not a number.
    """

    head: str = ""
    ticket: int = 0
    bulk: bool = False
    answer: Answer = Answer()

    @classmethod
    def read(cls, words: Sequence[str]) -> "_Entry":
        head, *rest = list(words) or [""]
        ticket, *_ = [w[1:] for w in rest if w.startswith("@")] or [""]
        word, seconds, *_ = [*(w for w in rest if not w.startswith("@")), "", ""]
        return cls(
            head,
            int(ticket) if _number(ticket) else 0,
            BULK in rest,
            Answer(word, int(seconds) if _number(seconds) else None),
        )

    def text(self) -> str:
        words = [self.head, f"@{self.ticket}"]
        if self.bulk:
            words.append(BULK)
        if self.answer.word:
            words.append(self.answer.word)
            if self.answer.batch_s is not None:
                words.append(str(self.answer.batch_s))
        return " ".join(words) + "\n"

    def place(self, pr: str) -> queue_state.Place:
        head = "" if self.head == NO_HEAD else self.head
        return queue_state.Place(pr, head, self.ticket, bulk=self.bulk)


class Line:
    """The line kept in `directory`, which is the turn's own unless a test moves it.

    `places` and `tip` only read, and read nothing from a missing directory. Every other method
    creates the directory.

    Raises:
        ValueError: From a method that takes a PR, when it is not a number.
        OSError: From any method but `places` and `tip`, when the directory or a file in it
            cannot be read or written.
    """

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory or lock_dir() / DIR_NAME

    def join(
        self, pr: str, head: str = NO_HEAD, ticket: int = 0, bulk: bool = False
    ) -> Standing:
        """Write the PR's place anew, with no answer; ticket 0 takes one from the clock."""
        self._open(pr)
        return self._join(pr, _Entry(head, ticket or time.time_ns(), bulk))

    def stand(
        self, pr: str, head: str = NO_HEAD, ticket: int = 0, bulk: bool = False
    ) -> Standing:
        """Refresh the PR's place, or join when it is missing or names another head or ticket."""
        self._open(pr)
        kept = self._entry(pr)
        if (kept.head, kept.ticket) != (head, ticket) or not ticket:
            return self._join(pr, _Entry(head, ticket or time.time_ns(), bulk))
        os.utime(self._dir / pr)
        return Standing(ticket, kept.answer, self._others(pr))

    def leave(self, pr: str) -> None:
        """Remove the PR's place, if this user wrote one."""
        self._open(pr)
        if self._words(pr):
            (self._dir / pr).unlink()

    def waiting(self, but: str) -> list[queue_state.Place]:
        """Each draft's place of this user that is fresh and has no answer, except the PR `but`'s.

        It removes this user's stale places.
        """
        self._open()
        oldest = time.time() - FRESH_S
        found = []
        for name in self._names():
            try:
                status = (self._dir / name).lstat()
                if status.st_uid != os.getuid():
                    continue
                if status.st_mtime < oldest:
                    (self._dir / name).unlink()
                    continue
            except OSError:
                # A landing left the line between the listing and this read.
                continue
            entry = self._entry(name)
            if name != but and entry.ticket and not entry.answer.word:
                found.append(entry.place(name))
        return [place for place in found if place.head]

    def answer(self, pr: str, head: str, what: Answer) -> None:
        """Write `what` into the PR's place, if it still names `head` and waits for an answer.

        A place answered `SPLIT` takes a second answer, and an empty one puts it back in the
        line. The place keeps its ticket and its lane.
        """
        self._open(pr)
        kept = self._entry(pr)
        if kept.head == head and kept.ticket and kept.answer.word in ("", SPLIT):
            self._replace(pr, _Entry(head, kept.ticket, kept.bulk, what).text())

    def record(self, pr: str, text: str) -> None:
        """Replace this user's state record for the PR with `text`.

        It removes this user's other records last written more than `RECORD_KEPT_S` ago.
        """
        self._open(pr)
        mine = f".{os.getuid()}.state"
        self._replace(pr + mine, text)
        oldest = time.time() - RECORD_KEPT_S
        for name in os.listdir(self._dir):
            if not name.endswith(mine) or not _number(name.removesuffix(mine)):
                continue
            try:
                status = (self._dir / name).lstat()
                if status.st_uid == os.getuid() and status.st_mtime < oldest:
                    (self._dir / name).unlink()
            except OSError:
                # Another landing of this user removed it first.
                continue

    def publish(self, pr: str, commit: str = NO_HEAD, prs: Iterable[str] = ()) -> None:
        """Replace this user's holder record.

        Args:
            pr: The PR whose landing holds the turn.
            commit: The commit its batch's run tests; the default says it tests no batch.
            prs: The batch's PRs.
        """
        self._open(pr)
        self._replace(f"tip.{os.getuid()}", " ".join([pr, commit, *prs]) + "\n")

    def places(self) -> dict[str, queue_state.Place]:
        """Every user's places by PR, stale and answered ones too."""
        try:
            read = {name: self._entry(name, anyone=True) for name in self._names()}
        except OSError:
            return {}
        return {pr: entry.place(pr) for pr, entry in read.items() if entry.ticket}

    def tip(self) -> tuple[str, tuple[str, ...]] | None:
        """The holder's PR and its batch's PRs, from the newest record; None for no batch."""
        try:
            tips = [p for p in self._dir.iterdir() if p.name.startswith("tip.")]
            tips = [p for p in tips if _number(p.name.removeprefix("tip."))]
            newest = max(tips, key=lambda p: p.lstat().st_mtime_ns, default=None)
        except OSError:
            return None
        words = self._words(newest.name, anyone=True) if newest else []
        if len(words) < 3 or words[1] == NO_HEAD:
            return None
        pr, _, *prs = words
        return (pr, tuple(prs)) if all(map(_number, (pr, *prs))) else None

    def _open(self, pr: str = "0") -> None:
        if not _number(pr):
            raise ValueError(f"not a pull request number: {pr}")
        try:
            self._dir.mkdir()
            self._dir.chmod(0o1777)  # a umask would otherwise keep other users out
        except FileExistsError:
            pass

    def _names(self) -> list[str]:
        """The name of each place, which is its PR's number."""
        return sorted(filter(_number, os.listdir(self._dir)))

    def _words(self, name: str, anyone: bool = False) -> list[str]:
        """The words of the file `name`; none when it is not this user's, unless `anyone`.

        Any user can leave a file at a place's name, so a link, a FIFO or anything else
        that is not a regular file holds none, and the read neither follows nor blocks.
        """
        try:
            fd = os.open(self._dir / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with open(fd, "rb") as handle:
                status = os.fstat(fd)
                if not stat.S_ISREG(status.st_mode):
                    return []
                if not anyone and status.st_uid != os.getuid():
                    return []
                return handle.read(_MAX_BYTES).decode(errors="replace").split()
        except OSError:
            return []

    def _entry(self, pr: str, anyone: bool = False) -> _Entry:
        return _Entry.read(self._words(pr, anyone))

    def _join(self, pr: str, entry: _Entry) -> Standing:
        self._replace(pr, entry.text())
        return Standing(entry.ticket, others=self._others(pr))

    def _others(self, pr: str) -> tuple[queue_state.Place, ...]:
        oldest = time.time() - FRESH_S
        found = []
        for name in self._names():
            if name == pr:
                continue
            try:
                if (self._dir / name).lstat().st_mtime < oldest:
                    continue
            except OSError:
                continue
            entry = self._entry(name, anyone=True)
            if entry.ticket and entry.answer.word not in (MERGED, CONFLICT):
                found.append(queue_state.Place(name, "", entry.ticket, bulk=entry.bulk))
        return tuple(found)

    def _replace(self, name: str, text: str) -> None:
        # A reader never finds a half-written file, and a link at its name is replaced, not
        # followed. Every user reads every place's ticket, whatever the writer's umask.
        scratch = self._dir / f".{name}.{os.getpid()}"
        with open(scratch, "x", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o644)
            handle.write(text)
        scratch.replace(self._dir / name)


class Place:
    """One landing's place in the line, and the ticket it keeps for as long as it lives.

    The first stand takes a ticket, and decides the place's lane.
    Every later one, after a leave too, writes the same ticket and lane back. A line that
    fails leaves the place doing nothing and reading no other ticket until the leave that
    ends the wait, and the next wait tries the line again.

    Args:
        bulk: Decides, once, whether the landing stands in the bulk lane (`lane.py`).

    Attributes:
        ticket: The ticket of the landing's first stand, or 0 before it.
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

    def _use[T](self, operation: Callable[[Line], T]) -> T | None:
        if self._line is None:
            return None
        try:
            return operation(self._line)
        except (OSError, ValueError) as exc:
            self._say(
                f"could not use the line for the landing turn ({exc}); waiting for the "
                "turn without it"
            )
            self._line = None
            return None

    def stand(self, head: str) -> tuple[Answer, tuple[queue_state.Place, ...]]:
        """Take the place with `head`, or refresh it, and read the line.

        A stand with a head other than the last one's starts the place anew, so an answer
        left for an earlier landing of the same head, or for the old head, is never read as
        this one's.

        Args:
            head: The draft's head a holder may stack, or "" for a landing with none.

        Returns:
            What the holder of the turn answered, and the other PRs' fresh places, each with
            its ticket and its lane.
        """
        kept, self._head = self._head == head, head
        if self._bulk is None:
            self._bulk = self._decide_bulk()
        bulk = self._bulk
        stood = self._use(
            lambda line: (line.stand if kept else line.join)(
                self._pr, head or NO_HEAD, self.ticket, bulk
            )
        )
        if stood is None:
            return Answer(), ()
        self.ticket = stood.ticket
        return stood.answer, stood.others

    def answer(self) -> Answer:
        """What the holder of the turn answered this landing's place."""
        return self.stand(self._head)[0] if self._head is not None else Answer()

    def leave(self) -> None:
        """Give the place up, keeping the ticket for the next stand and trying a failed line again."""
        if self._head is not None:
            self._head = None
            self._use(lambda line: line.leave(self._pr))
        self._line = self._reach
