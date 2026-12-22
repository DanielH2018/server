"""`land.sh --status`: every landing's state, its place in the queue, and the turn's locks.

It prints one compact JSON object, and it only reads. The deploy UI runs it in place of
reading the landing files itself (`hosts/components/deploy-ui/CLAUDE.md`, *Landing queue*).

The read sees the landings of both hosts from the turn host alone. A landing writes its
state record, `<pr>.<uid>.state`, into the line's directory there at each change of state
(`transitions.py`), through ssh from daniel-server. The same directory holds each waiting
landing's place, with its ticket, and the holder's record `tip.<uid>` (`line.py`). The turn,
serial, `next`, slot and PR locks are files beside that directory, read from `/proc/locks`
(`flock.holder_pid`), so the read takes no lock and cannot make a landing's own attempt
fail. Off the turn host it refuses, because that host's directory holds no landing.

Any user can create a file in the line's sticky directory, so the reader opens a file without
following a link or blocking, and reads only a regular file of at most `MAX_RECORD_BYTES`.
It does not read through `line._op`, which creates the directory. A file that is not a record is skipped. A record this user
cannot read is counted in `unavailable`, because the landing would otherwise vanish.

Typical usage example:

    land.sh --status | jq '.landings[] | {pr, state, queue}'
"""

import json
import os
import re
import stat
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from deploy_tools.land_lib import line, next_grant, serial_lock, slots, turn
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.landing_state import State
from deploy_tools.land_lib.core.queue_state import Place
from deploy_tools.land_lib.outcome import (
    HINTS,
    NEXT_LABELS,
    PROMOTION_CAUSES,
    REGRADED_BY,
    SOAK_CAUSES,
    Next,
)
from deploy_tools.land_lib.transitions import Progress
from deploy_tools.land_lib import record_endings
from lib import flock

# A record is a few hundred bytes; a larger file is not one.
MAX_RECORD_BYTES = 64 * 1024
_RECORD_NAME = re.compile(r"\d+\.\d+\.state")
_PLACE_NAME = re.compile(r"\d+")
_TIP_NAME = re.compile(r"tip\.\d+")
_JOBS_NAME = re.compile(r"jobs\.\d+")
_COMMIT = re.compile(r"[0-9a-f]{40}")

LABELS: dict[str, str] = {
    State.ARMED: "Armed",
    State.HANDED_OFF: "Handed off",
    State.OWN_RUN: "Own CI run",
    State.QUEUED: "Queued",
    State.AHEAD: "Next grant, run started",
    State.HOLDING: "Holding the turn",
    State.YIELDED: "Yielded",
    State.TESTING: "Testing",
    State.SPLIT: "Split",
    State.PROVING: "Proving",
    State.MERGING: "Merging",
    State.REJOINING: "Rejoining",
    State.NO_TURN: "No turn",
    State.MERGED: "Merged",
    State.RESOLVING: "Resolving",
    State.MASTER_CI: "Master CI",
    State.PROMOTING: "Promoting",
    State.HOST_WAIT: "Host wait",
    State.GRADING: "Grading",
    State.VERDICT: "Verdict",
}

AFTER_MERGE = "after the merge"
# The pipeline's stages, in order, each with its states in the order the deploy UI lists them.
# `ahead` precedes `queued`: `queue_machine` grants `next` only to the first-ranked place outside
# the holder's batch, so that landing takes the turn next.
STAGES: tuple[tuple[str, tuple[State, ...]], ...] = (
    (
        "before the turn",
        (
            State.ARMED,
            State.HANDED_OFF,
            State.OWN_RUN,
            State.AHEAD,
            State.QUEUED,
            State.YIELDED,
            State.NO_TURN,
        ),
    ),
    (
        "in the turn",
        (
            State.HOLDING,
            State.TESTING,
            State.SPLIT,
            State.PROVING,
            State.MERGING,
            State.REJOINING,
        ),
    ),
    (
        AFTER_MERGE,
        (
            State.MERGED,
            State.RESOLVING,
            State.MASTER_CI,
            State.PROMOTING,
            State.HOST_WAIT,
            State.GRADING,
        ),
    ),
    ("ended", (State.VERDICT,)),
)
_MERGED = frozenset(dict(STAGES)[AFTER_MERGE])

# Where the newest of these states leaves a landing in the turn's queue. "" is out of it.
_QUEUE_OF: dict[str, str] = {
    State.QUEUED: "waiting",
    State.HOLDING: "turn",
    State.YIELDED: "stepped-out",
    State.NO_TURN: "",
    State.REJOINING: "",
    State.MERGED: "",
}
_QUEUE_RANK = {"turn": 0, "waiting": 1, "stepped-out": 2, "": 3}
_ALIVE_RANK = {True: 0, None: 1, False: 2}


@dataclass(frozen=True)
class Labelled:
    state: str
    label: str


@dataclass(frozen=True)
class Lane:
    """One stage of the pipeline, with its states in the order the deploy UI lists them.

    Attributes:
        name: The stage's name.
        states: The stage's states, each with its label.
        live: False for the stage a landing is in once it names its verdict. The deploy UI
            draws a lane for each live stage only.
    """

    name: str
    states: tuple[Labelled, ...]
    live: bool


def stages() -> tuple[Lane, ...]:
    """`STAGES` with each state's label, for the deploy UI to lay its columns out by."""
    return tuple(
        Lane(
            name,
            tuple(Labelled(s, label(s)) for s in members),
            live=State.VERDICT not in members,
        )
        for name, members in STAGES
    )


def label(state: str) -> str:
    """The deploy UI's name for `state`, or the raw name for a state this code does not know."""
    return LABELS.get(state, state)


@dataclass(frozen=True)
class Record:
    """One landing's state record, as `transitions.Transitions._write` writes it.

    Attributes:
        history: Each state before `state`, oldest first, with the epoch second it began.
        since: The epoch second the landing entered `state`.
        reason: What a landing in `yielded` gave the turn back to wait for, or why a draft in
            `queued` or `ahead` holds no `next` grant, or "". A record
            a landing on older code wrote has no such field, which reads as "".
        cause, tags, next: An ended landing's `transitions.Ending`, its verdict's cause, its
            deploy tags and its `next` action. Each reads as "" or no tags before the verdict,
            and in a record a landing on older code wrote.
        merged_at: The epoch second the landing first entered a state after the merge
            (`AFTER_MERGE`), no earlier than its merge, or None before it.
    """

    pr: str
    host: str
    pid: int
    state: str
    since: float
    history: tuple[tuple[str, float], ...]
    progress: Progress | None
    verdict: str
    reason: str
    cause: str
    tags: tuple[str, ...]
    next: str
    merged_at: float | None

    @classmethod
    def parse(cls, raw: dict) -> "Record":
        """The record from its parsed JSON.

        Raises:
            KeyError, TypeError, ValueError, AttributeError: the object is not a record.
        """
        p = raw["progress"]
        state, since = str(raw["state"]), float(raw["since"])
        history = tuple((str(h["state"]), float(h["since"])) for h in raw["history"])
        return cls(
            pr=str(raw["pr"]),
            host=str(raw["host"]),
            pid=int(raw["pid"]),
            state=state,
            since=since,
            history=history,
            progress=Progress(int(p["done"]), int(p["total"]), str(p["what"]))
            if p
            else None,
            verdict=str(raw.get("verdict") or ""),
            reason=str(raw.get("reason") or ""),
            cause=str(raw.get("cause") or ""),
            tags=tuple(str(t) for t in raw.get("tags") or ()),
            next=str(raw.get("next") or ""),
            merged_at=next(
                (t for s, t in (*history, (state, since)) if s in _MERGED), None
            ),
        )

    def queue(self) -> tuple[str, float]:
        """Where the landing stands in the turn's queue, and since when.

        The newest turn state the landing passed through decides it: `turn` after `holding`,
        `waiting` after `queued`, `stepped-out` after `yielded`, and "" once it left the turn
        or never asked for it.
        """
        for state, since in reversed((*self.history, (self.state, self.since))):
            if state in _QUEUE_OF:
                return _QUEUE_OF[state], since
        return "", self.since


@dataclass(frozen=True)
class Records:
    """What one read of the records directory found.

    Attributes:
        live: Each PR's newest readable record in the window that names no verdict.
        unavailable: Why the directory or some records could not be read; "" when all could.
        ended: Each PR's newest record in the window that names its verdict.
    """

    live: list[Record]
    unavailable: str
    ended: list[Record] = field(default_factory=list)


def read_records(directory: Path, now: float) -> Records:
    """Each PR's newest record in `directory`, and what could not be read.

    A PR landed by two users has a record from each, and the newest `since` is the live one.
    A missing directory is no landing.
    """
    try:
        names = [p for p in directory.iterdir() if _RECORD_NAME.fullmatch(p.name)]
    except FileNotFoundError:
        return Records([], "")
    except OSError as exc:
        return Records([], f"{directory.name}: {exc}")
    newest: dict[str, Record] = {}
    unreadable = 0
    for path in names:
        try:
            raw = _read(path)
        except PermissionError:
            unreadable += 1
            continue
        except OSError:
            continue
        try:
            record = Record.parse(json.loads(raw.decode("utf-8")))
        except KeyError, TypeError, ValueError, AttributeError:
            continue
        if now - record.since > line.RECORD_KEPT_S:
            continue
        if record.pr not in newest or record.since > newest[record.pr].since:
            newest[record.pr] = record
    return Records(
        [r for r in newest.values() if r.state != State.VERDICT],
        f"{unreadable} state record(s) in {directory.name} cannot be read"
        if unreadable
        else "",
        [r for r in newest.values() if r.state == State.VERDICT],
    )


def _read(path: Path) -> bytes:
    """The bytes of the regular file at `path`, never following a link or blocking.

    Raises:
        PermissionError: this user cannot read the file.
        OSError: the file is a link, is not a regular file, is too large, or is gone.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path.name} is not a regular file")
        data = os.read(fd, MAX_RECORD_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_RECORD_BYTES:
        raise OSError(f"{path.name} is larger than a state record")
    return data


def _words(path: Path) -> list[str]:
    """The words of the small file at `path`, or none when it cannot be read."""
    try:
        return _read(path).decode("utf-8", errors="replace").split()
    except OSError:
        return []


def _places(directory: Path) -> dict[str, Place]:
    """Each landing's place in the line, by PR, with its ticket and its lane.

    A place holds its head, then `@<ticket>` in nanoseconds, then `@bulk` for a bulk
    landing, then any answer (`line.py`). A place with no ticket reads as ticket 0, older
    than every ticket, and one whose ticket is not a number is left out.
    """
    try:
        names = [p for p in directory.iterdir() if _PLACE_NAME.fullmatch(p.name)]
    except OSError:
        return {}
    found = {}
    for path in names:
        words = _words(path)
        tickets = [w[1:] for w in words[1:] if w.startswith("@")]
        if not words:
            continue
        if not tickets:
            found[path.name] = Place(path.name)
        elif tickets[0].isascii() and tickets[0].isdigit():
            bulk = line.BULK in words[1:]
            found[path.name] = Place(path.name, ticket=int(tickets[0]), bulk=bulk)
    return found


def _tip(directory: Path) -> tuple[str, tuple[str, ...]] | None:
    """The newest holder's record that names a commit: the holder's PR and its batch's PRs."""
    try:
        names = [p for p in directory.iterdir() if _TIP_NAME.fullmatch(p.name)]
        newest = max(names, key=lambda p: p.lstat().st_mtime_ns, default=None)
    except OSError:
        return None
    words = _words(newest) if newest else []
    if len(words) < 3 or not _COMMIT.fullmatch(words[1]):
        return None
    pr, prs = words[0], tuple(words[2:])
    if not all(w.isascii() and w.isdigit() for w in (pr, *prs)):
        return None
    return pr, prs


@dataclass(frozen=True)
class Jobs:
    """The CI jobs in flight against GitHub's cap, as a landing last counted them.

    Attributes:
        running: The jobs queued or running, as `next_grant.jobs_in_flight` counts them.
        of: The cap, `queue_machine.JOB_CAP`.
        read_at: The epoch second the count was read.
        stale: Whether the count is older than `line.FRESH_S`, the age at which the line
            reads a landing as gone.
    """

    running: int
    of: int
    read_at: float
    stale: bool


def _jobs(directory: Path, now: float) -> Jobs | None:
    """The newest count of the CI jobs in flight, or None when no landing wrote one."""
    try:
        names = [p for p in directory.iterdir() if _JOBS_NAME.fullmatch(p.name)]
        newest = max(names, key=lambda p: p.lstat().st_mtime_ns, default=None)
        read_at = newest.lstat().st_mtime if newest else 0.0
    except OSError:
        return None
    words = _words(newest) if newest else []
    if len(words) != 1 or not (words[0].isascii() and words[0].isdigit()):
        return None
    stale = now - read_at > line.FRESH_S
    return Jobs(int(words[0]), queue_machine.JOB_CAP, read_at, stale)


@dataclass(frozen=True)
class Passed:
    """A state a landing passed through, and the epoch second it began."""

    state: str
    label: str
    since: float


@dataclass(frozen=True)
class Landing:
    """One live landing, as `--status` prints it under `landings`.

    Attributes:
        alive: True while the landing runs, False once its process is gone on the turn host,
            None when no source can tell.
        queue: `turn`, `waiting`, `stepped-out`, or "" for a landing out of the queue.
        position: The waiting landing's rank from 1, or None.
        bulk: Whether its place in the line stands in the bulk lane (`lane.py`), which
            ranks it behind the single-task landings that asked soon after it.
        merged: Whether its state comes after the merge (`AFTER_MERGE`).
        reason: What a stepped-out landing waits for, why a waiting draft holds no `next`
            grant, or "" (`Record.reason`).
    """

    pr: str
    host: str
    pid: int
    state: str
    label: str
    since: float
    history: tuple[Passed, ...]
    progress: Progress | None
    alive: bool | None
    queue: str
    position: int | None
    bulk: bool
    merged: bool
    reason: str


def landings(records: Sequence[Record], hostname: str, lock_dir: Path) -> list[Landing]:
    """One row per live landing: the turn's holder, the waiting in order, then the rest.

    The waiting landings rank by their place in the line, in the order
    `queue_machine.schedule` serves them, and `position` numbers them from 1. A landing with
    no place ranks by the time it entered `queued`. `bulk` is read from the same place.

    Only a live landing holds a place in the queue. A record's pid belongs to the host that
    wrote it, so a landing on this host is alive while `/proc` holds its pid, and died once it
    does not. One on another host is alive while its PR lock in `lock_dir` is held, which it
    holds through an ssh session the turn host frees once its heartbeat stops (`pr_lock.py`).
    A free PR lock proves nothing, because a landing goes on without the lock when it cannot
    take or keep it, so that landing's liveness is None: out of the queue, but not called
    dead. Rows sort live, unknown, then died. `read` ends an unknown one whose verdict its
    host logged.

    Raises:
        OSError: `/proc/locks` cannot be read.
    """
    places = _places(lock_dir / line.DIR.name)
    placed = []
    for r in records:
        alive: bool | None
        if r.host.split(".")[0] == hostname.split(".")[0]:
            alive = Path(f"/proc/{r.pid}").exists()
        else:
            pr_lock = lock_dir / serial_lock.lock_name(r.pr)
            alive = None if flock.holder_pid(str(pr_lock)) is None else True
        where, queued_at = r.queue() if alive else ("", r.since)
        place = places.get(r.pr)
        if where == "waiting" and place:
            queued_at = queue_machine.order(place)[0] / 1e9
        rank = (_ALIVE_RANK[alive], _QUEUE_RANK[where], queued_at, r.pr)
        placed.append((rank, r, alive, where, bool(place and place.bulk)))
    placed.sort(key=lambda p: p[0])
    rows, waiting = [], 0
    for _, r, alive, where, bulk in placed:
        waiting += where == "waiting"
        rows.append(
            Landing(
                pr=r.pr,
                host=r.host,
                pid=r.pid,
                state=r.state,
                label=label(r.state),
                since=r.since,
                history=tuple(Passed(s, label(s), t) for s, t in r.history),
                progress=r.progress,
                alive=alive,
                queue=where,
                position=waiting if where == "waiting" else None,
                bulk=bulk,
                merged=r.state in _MERGED,
                reason=r.reason,
            )
        )
    return rows


@dataclass(frozen=True)
class Held:
    """Whether a lock is held, and the PR whose landing holds it, or ""."""

    held: bool
    pr: str


@dataclass(frozen=True)
class Slots:
    used: int
    of: int


@dataclass(frozen=True)
class Batch:
    """The PRs whose merges make the tree the turn's holder `pr` tests."""

    pr: str
    prs: tuple[str, ...]


@dataclass(frozen=True)
class TurnLocks:
    """The turn's locks, as `--status` prints them under `turn`.

    Attributes:
        batch: The batch the holder of the turn tests, or None when it names none.
        jobs: The CI jobs in flight, or None when no landing has counted them.
    """

    turn_held: bool
    serial: Held
    slots: Slots
    next: Held
    batch: Batch | None
    jobs: Jobs | None


def turn_locks(lock_dir: Path, rows: Sequence[Landing], now: float) -> TurnLocks:
    """The turn, serial and `next` locks, the slots in use, the batch in the turn and the jobs.

    The jobs are the count a landing asking for the `next` grant last wrote beside the line,
    stale past `line.FRESH_S` of `now`.

    The serial holder's number counts only while that PR's own landing lock is held
    (`serial_lock.holder`). The `next` lock names its holder by the live landing in `ahead`,
    because the lock's pid can be an ssh session's. The holder's record also outlives its
    landing, so its batch counts only while the PR it names holds the turn in `rows`. A lock
    file that does not exist is free.

    Raises:
        OSError: `/proc/locks` cannot be read.
    """

    def held(name: str) -> bool:
        return flock.holder_pid(str(lock_dir / name)) is not None

    live = [r for r in rows if r.alive]
    turn_pr = next((r.pr for r in live if r.queue == "turn"), "")
    next_held = held(next_grant.LOCK_NAME)
    next_pr = (
        next((r.pr for r in live if r.state == State.AHEAD), "") if next_held else ""
    )
    tip = _tip(lock_dir / line.DIR.name)
    serial_pr = serial_lock.holder(
        str(lock_dir / serial_lock.SERIAL_NAME),
        str(lock_dir / serial_lock.HOLDER_NAME),
        str(lock_dir / serial_lock.lock_name("{pr}")),
    )
    return TurnLocks(
        turn_held=held(turn.LOCK.name),
        serial=Held(serial_pr is not None, serial_pr or ""),
        slots=Slots(sum(held(n) for n in slots.SLOT_NAMES), len(slots.SLOT_NAMES)),
        next=Held(next_held, next_pr),
        batch=Batch(*tip) if tip and tip[0] == turn_pr else None,
        jobs=_jobs(lock_dir / line.DIR.name, now),
    )


@dataclass(frozen=True)
class Hint:
    """A verdict's tone, `ok`, `none`, `warn` or `bad`, and the step it asks for."""

    tone: str
    hint: str


@dataclass(frozen=True)
class NextAction:
    """A `next` action's words, and whether it is finished, needing nothing more.

    Attributes:
        promotion: Whether the action waits only on master CI or DEPLOY_HOLD to clear, so
            that a later promotion of a green commit pushed after the landing's merge
            (`Record.merged_at`) deploys its merge commit.
        by_hand: Whether the action is a step the operator does by hand, which no read can
            see done, so the deploy UI lets the operator dismiss the row once it is.
    """

    label: str
    finished: bool
    promotion: bool
    by_hand: bool


@dataclass(frozen=True)
class Status:
    """What `--status` prints, as one JSON object.

    Attributes:
        unavailable: Why some records could not be read; "" when all could.
        ended: Each landing in the window that named its verdict, newest first.
        stages: The pipeline's stages, each with its states and their labels.
        verdicts: Each verdict's tone and hint, by its name.
        next: Each `next` action of `LAND-RESULT:`, by its name.
        promotion_causes: The causes, as an `ended` row names them, of a landing whose one
            open action is the promotion of its green merge commit (`outcome.PROMOTION_CAUSES`).
            A row whose cause is not listed, "" included, says nothing about promotion.
        regraded_by: Each verdict that a later landing of the same tags settles, to the
            verdict that landing ends with (`outcome.REGRADED_BY`).
        soak_causes: The causes, as an `ended` row names them, of a merged landing whose soak
            failed, which a later soak that passes past its merge commit settles
            (`outcome.SOAK_CAUSES`).
    """

    landings: tuple[Landing, ...]
    unavailable: str
    turn: TurnLocks
    ended: tuple[Record, ...]
    stages: tuple[Lane, ...]
    verdicts: dict[str, Hint]
    next: dict[str, NextAction]
    promotion_causes: tuple[str, ...]
    regraded_by: dict[str, str]
    soak_causes: tuple[str, ...]


def read(
    lock_dir: Path,
    hostname: str,
    now: float,
    verdicts: Callable[[str], list[dict]] = record_endings.logged_verdicts,
) -> Status:
    """The status, read from the landing locks and the line in `lock_dir`.

    A landing on another host whose liveness is unknown reads as ended once that host's
    verdict log holds its verdict (`record_endings.py`), so a record that stopped short of its
    verdict does not stay live for the records' window.

    Args:
        lock_dir: The directory of the turn's locks, which holds the line's directory.
        hostname: The host the read runs on, which tells a local landing's pid from a
            remote one's.
        now: The epoch second the records' window ends at.
        verdicts: Reads the newest verdict-log line of each PR on the named host, raising
            `observability.Unreadable` when the host does not answer.

    Raises:
        OSError: `/proc/locks` cannot be read.
    """
    found = read_records(lock_dir / line.DIR.name, now)
    rows = landings(found.live, hostname, lock_dir)
    unknown = {row.pr for row in rows if row.alive is None}
    logged = record_endings.ended(found.live, unknown, verdicts)
    rows = [row for row in rows if row.pr not in logged]
    ended = (*found.ended, *logged.values())
    return Status(
        landings=tuple(rows),
        unavailable=found.unavailable,
        turn=turn_locks(lock_dir, rows, now),
        ended=tuple(sorted(ended, key=lambda r: r.since, reverse=True)),
        stages=stages(),
        verdicts={v: Hint(*hint) for v, hint in HINTS.items()},
        next={
            n: NextAction(
                text,
                n is Next.DONE,
                n is Next.WAIT_LANDING_CLEAR,
                n is Next.APPLY_BY_HAND,
            )
            for n, text in NEXT_LABELS.items()
        },
        promotion_causes=tuple(sorted(PROMOTION_CAUSES)),
        regraded_by={str(v): str(by) for v, by in REGRADED_BY.items()},
        soak_causes=tuple(sorted(SOAK_CAUSES)),
    )


def main(hostname: str) -> int:
    """Print the status as one compact JSON line; exit 1, naming why, when it cannot be read."""
    moved = os.environ.get(serial_lock.TURN_DIR_ENV)
    if not moved and not serial_lock.is_turn_host(hostname):
        print(
            f"land.sh --status reads the landing line on {serial_lock.TURN_HOST}; "
            "run it there",
            file=sys.stderr,
        )
        return 1
    lock_dir = Path(moved) if moved else serial_lock.LOCK_DIR
    try:
        found = read(lock_dir, hostname, time.time())
    except OSError as exc:
        print(f"land.sh --status: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(found)))
    return 0
