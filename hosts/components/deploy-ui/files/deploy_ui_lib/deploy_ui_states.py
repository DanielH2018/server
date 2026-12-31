"""Each landing's state and the turn's locks, as `land.sh --status` prints them.

land_lib owns the landing states, the queue, the locks and the words for each verdict, and
`land.sh --status` prints them as one JSON object (`scripts/deploy_tools/land_lib/land_status.py`).
The daemon cannot import land_lib, so it runs that verb in the primary checkout and parses
what it prints. `StatusReader` caches one read for `CACHE_S`, so the in-flight
panel and the Changes table share it.
"""

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field

from deploy_ui_lib.deploy_ui_reads import CheckoutLags, Unavailable

STATUS = ("scripts/deploy_tools/land.sh", "--status")
STATUS_TIMEOUT_S = 20
# One read answers every panel for this long; on daniel-box the verb takes 0.22-0.35 s.
CACHE_S = 5
# A landing that ended this long ago leaves `/api/inflight`'s `ended_prs`.
ENDED_SHOWN_S = 3600
_NO_HINT = ("warn", "")


@dataclass(frozen=True)
class Progress:
    done: int
    total: int
    what: str


@dataclass(frozen=True)
class Passed:
    """A state a landing passed through, and the epoch second it began."""

    state: str
    label: str
    since: float


@dataclass(frozen=True)
class Landing:
    """One live landing, as `land.sh --status` prints it under `landings`.

    Attributes:
        alive: True while the landing runs, False once its process is gone, None when no
            source can tell.
        queue: `turn`, `waiting`, `stepped-out`, or "" for a landing out of the queue.
        position: the waiting landing's rank from 1, or None.
        bulk: whether it stands in the bulk lane, False when the checkout's `land.sh` does
            not print it yet.
        merged: whether its state comes after the merge.
        reason: what a stepped-out landing waits for, or "".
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

    @classmethod
    def parse(cls, raw: dict) -> "Landing":
        p = raw["progress"]
        return cls(
            pr=str(raw["pr"]),
            host=str(raw["host"]),
            pid=int(raw["pid"]),
            state=str(raw["state"]),
            label=str(raw["label"]),
            since=float(raw["since"]),
            history=tuple(
                Passed(str(h["state"]), str(h["label"]), float(h["since"]))
                for h in raw["history"]
            ),
            progress=Progress(int(p["done"]), int(p["total"]), str(p["what"]))
            if p
            else None,
            alive=None if raw["alive"] is None else bool(raw["alive"]),
            queue=str(raw["queue"]),
            position=None if raw["position"] is None else int(raw["position"]),
            bulk=bool(raw.get("bulk")),
            merged=bool(raw["merged"]),
            reason=str(raw["reason"]),
        )


@dataclass(frozen=True)
class Ended:
    """A landing that named its verdict, within the records' window.

    Attributes:
        cause: the verdict's cause, or "".
        tags: the landing's deploy tags.
        next: the landing's `next` action, or "" for a record written before land_lib
            recorded one.
        merged_at: the epoch second the landing first passed its merge, or None when it
            never did or the checkout's `land.sh` does not print it yet.
        history: each state before `state`, oldest first, with the epoch second it began.
        failed: the tags the landing found unhealthy, or none when its record names none.
    """

    pr: str
    host: str
    state: str
    verdict: str
    since: float
    cause: str
    tags: frozenset[str]
    next: str
    merged_at: float | None
    history: tuple[tuple[str, float], ...] = ()
    failed: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, raw: dict) -> "Ended":
        return cls(
            pr=str(raw["pr"]),
            host=str(raw["host"]),
            state=str(raw["state"]),
            verdict=str(raw["verdict"]),
            since=float(raw["since"]),
            cause=str(raw["cause"]),
            tags=frozenset(str(t) for t in raw["tags"]),
            next=str(raw["next"]),
            failed=frozenset(str(t) for t in raw.get("failed") or ()),
            merged_at=None if raw.get("merged_at") is None else float(raw["merged_at"]),
            history=tuple((str(s), float(t)) for s, t in raw.get("history", ())),
        )

    @property
    def landing(self) -> str:
        """The key of this one landing: a later landing of the same PR has another."""
        return f"{self.pr}.{self.host}.{self.since}"


@dataclass(frozen=True)
class NextAction:
    """A `next` action of a landing's record, in the page's words.

    Attributes:
        finished: whether the action needs nothing more.
        promotion: whether a later promotion of a green commit pushed after the landing's
            merge settles the action.
        by_hand: whether the operator does the action by hand, so the page lets the operator
            dismiss the row once it is done.
    """

    label: str
    finished: bool
    promotion: bool
    by_hand: bool


@dataclass(frozen=True)
class Status:
    """One read of `land.sh --status`.

    Attributes:
        unavailable: why the read, or some records, could not be read; "" when all could.
        lagging: why the checkout's code cannot answer the read yet; "" when it can.
        turn: the turn's locks as the verb prints them, or None when the read failed.
        stages: the pipeline's stages, each with its states and their labels.
        hints: each verdict's tone and next step.
        next_actions: each `next` action a landing's record names.
        promotion_causes: each cause of a landing whose one open action was the promotion of
            its green merge commit.
        regraded_by: each verdict a later landing of the tags that failed settles, to the verdict
            that landing ends with.
        soak_causes: each cause of a merged landing whose soak failed, which a later soak
            that passed past its merge commit settles.
    """

    landings: tuple[Landing, ...]
    ended: tuple[Ended, ...]
    unavailable: str
    turn: dict | None
    stages: list
    hints: dict[str, tuple[str, str]]
    next_actions: dict[str, NextAction]
    promotion_causes: frozenset[str] = frozenset()
    regraded_by: Mapping[str, str] = field(default_factory=dict)
    soak_causes: frozenset[str] = frozenset()
    lagging: str = ""

    @classmethod
    def parse(cls, raw: dict) -> "Status":
        """The status from the verb's parsed JSON.

        The daemon can run newer code than the checkout's `land.sh` for one
        `homelab-checkout-sync` interval, so a key added to the read after
        `promotion_causes` reads, while absent, as the value that keeps every flag.

        Raises:
            KeyError, TypeError, ValueError, AttributeError: the object is not a status.
        """
        return cls(
            landings=tuple(Landing.parse(r) for r in raw["landings"]),
            ended=tuple(Ended.parse(r) for r in raw["ended"]),
            unavailable=str(raw["unavailable"]),
            turn=dict(raw["turn"]),
            stages=list(raw["stages"]),
            hints={
                str(v): (str(h["tone"]), str(h["hint"]))
                for v, h in raw["verdicts"].items()
            },
            next_actions={
                str(n): NextAction(
                    str(a["label"]),
                    bool(a["finished"]),
                    bool(a.get("promotion")),
                    bool(a.get("by_hand")),
                )
                for n, a in raw["next"].items()
            },
            promotion_causes=frozenset(str(c) for c in raw["promotion_causes"]),
            regraded_by={
                str(v): str(by) for v, by in (raw.get("regraded_by") or {}).items()
            },
            soak_causes=frozenset(str(c) for c in raw.get("soak_causes") or ()),
        )

    @classmethod
    def failed(cls, why: str) -> "Status":
        """A read that failed, naming why, with no landing and no lock state."""
        return cls((), (), why, None, [], {}, {})

    @classmethod
    def lags(cls, why: str) -> "Status":
        """A read the checkout's code does not take yet, with no landing and no lock state."""
        return cls((), (), "", None, [], {}, {}, lagging=why)

    def hint(self, verdict: str) -> tuple[str, str]:
        """The tone and next step of `verdict`; a verdict the read does not name warns."""
        return self.hints.get(verdict, _NO_HINT)


class StatusReader:
    """`land.sh --status`, read once per `cache_s` however many callers ask.

    Args:
        out: `App._out`, which runs an argv in the repo and raises `Unavailable`.
        cache_s: how long one read answers for.
    """

    def __init__(self, out: Callable[..., str], cache_s: float = CACHE_S) -> None:
        self._out, self._cache_s = out, cache_s
        self._lock = threading.Lock()
        self._cache: tuple[float, Status] | None = None

    def __call__(self) -> Status:
        """The newest read, or a fresh one once it is `cache_s` old; never raises."""
        with self._lock:
            if self._cache and time.monotonic() - self._cache[0] < self._cache_s:
                return self._cache[1]
            try:
                found = Status.parse(
                    json.loads(self._out(list(STATUS), STATUS_TIMEOUT_S))
                )
            except CheckoutLags as exc:
                found = Status.lags(f"land.sh --status: {exc}")
            except Unavailable as exc:
                found = Status.failed(f"land.sh --status: {str(exc)[:200]}")
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                found = Status.failed(f"land.sh --status printed no status: {exc}")
            self._cache = (time.monotonic(), found)
            return found


def landing_rows(status: Status, now: float) -> list[dict]:
    """Each live landing as `/api/inflight` serializes it, with its time in its state."""
    return [
        {**asdict(r), "in_state_s": max(0, int(now - r.since))} for r in status.landings
    ]


def ended_prs(status: Status, now: float) -> list[str]:
    """The PR of each landing that ended within `ENDED_SHOWN_S`, in the read's order."""
    return [r.pr for r in status.ended if now - r.since <= ENDED_SHOWN_S]
