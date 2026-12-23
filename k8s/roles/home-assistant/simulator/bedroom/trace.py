"""Questions a rule asks of a played day.

A `Trace` turns the room's journal into step functions of time, and a `Span` is a stretch of time in
which something held. Times are epoch seconds.
"""

from bisect import bisect_right
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from bedroom.day import ZONE

Entry = tuple[float, str, dict[str, Any]]


@dataclass(frozen=True)
class Span:
    """From `start` up to `end`."""

    start: float
    end: float

    @property
    def seconds(self) -> float:
        return self.end - self.start

    def __contains__(self, moment: float) -> bool:
        return self.start <= moment < self.end


class Steps[T]:
    """A value that changes at known moments and holds in between."""

    def __init__(self, changes: Iterable[tuple[float, T]], before: T, end: float):
        rows = list(changes)
        self._times = [at for at, _ in rows]
        self._values = [value for _, value in rows]
        self._before = before
        self._end = end

    def at(self, moment: float) -> T:
        """The value at `moment`, counting a change made at that very moment."""
        index = bisect_right(self._times, moment)
        return self._values[index - 1] if index else self._before

    def changes(self) -> list[tuple[float, T, T]]:
        """Each change as `(time, old, new)`."""
        olds = [self._before, *self._values]
        return [
            (at, old, new)
            for at, old, new in zip(self._times, olds, self._values, strict=False)
            if old != new
        ]

    def spans(self, holds: Callable[[T], bool], start: float) -> list[Span]:
        """The stretches from `start` in which the value satisfies `holds`."""
        edges = [start, *(t for t in self._times if t > start), self._end]
        found: list[Span] = []
        for left, right in zip(edges, edges[1:], strict=False):
            if right <= left or not holds(self.at(left)):
                continue
            if found and found[-1].end == left:
                found[-1] = Span(found[-1].start, right)
            else:
                found.append(Span(left, right))
        return found


def overlap(one: list[Span], other: list[Span]) -> list[Span]:
    """Where a span of each list holds."""
    pairs = [Span(max(a.start, b.start), min(a.end, b.end)) for a in one for b in other]
    return sorted((s for s in pairs if s.seconds > 0), key=lambda s: s.start)


def without(spans: list[Span], cut: list[Span]) -> list[Span]:
    """`spans` with every stretch of `cut` taken out."""
    for hole in cut:
        spans = [
            piece
            for s in spans
            for piece in (
                Span(s.start, min(s.end, hole.start)),
                Span(max(s.start, hole.end), s.end),
            )
            if piece.seconds > 0
        ]
    return spans


class Trace:
    """One played day, from `start` to `end`."""

    def __init__(self, journal: list[Entry], start: float, end: float):
        self.journal = journal
        self.start = start
        self.end = end
        self._kept: dict[object, Steps[Any]] = {}

    def entries(self, kind: str, **match: object) -> list[tuple[float, dict[str, Any]]]:
        """The journal's entries of one kind whose details equal `match`."""
        return [
            (at, details)
            for at, name, details in self.journal
            if name == kind and all(details.get(k) == v for k, v in match.items())
        ]

    def _steps[T](
        self, key: object, changes: Callable[[], Iterable[tuple[float, T]]], before: T
    ) -> Steps[T]:
        if key not in self._kept:
            self._kept[key] = Steps(changes(), before, self.end)
        return self._kept[key]

    def place(self) -> Steps[str]:
        """Where the person really is: `room`, `house` or `out`."""
        rows = self.entries("person")
        return self._steps(
            "place", lambda: [(at, str(d["place"])) for at, d in rows], "house"
        )

    def asleep(self) -> Steps[bool]:
        """Whether the person is really asleep."""
        rows = self.entries("person")
        return self._steps(
            "asleep", lambda: [(at, bool(d["asleep"])) for at, d in rows], False
        )

    def level(self) -> Steps[float]:
        """The bulbs' real mean output, in percent."""
        rows = self.entries("level")
        return self._steps(
            "level", lambda: [(at, float(d["mean"])) for at, d in rows], 0.0
        )

    def bulbs(self) -> Steps[list[float]]:
        """Each bulb's real output, in percent."""
        rows = self.entries("level")
        return self._steps(
            "bulbs", lambda: [(at, list(d["bulbs"])) for at, d in rows], [0.0] * 3
        )

    def fan(self) -> Steps[int]:
        """The fan's real level; 0 is off."""
        rows = self.entries("fan")
        return self._steps(
            "fan",
            lambda: [(at, int(d["level"]) if d["on"] else 0) for at, d in rows],
            0,
        )

    def plug(self) -> Steps[bool]:
        """Whether the purifier's plug is really on."""
        rows = self.entries("plug")
        return self._steps(
            "plug", lambda: [(at, bool(d["on"])) for at, d in rows], False
        )

    def reading(self, entity: str, before: str = "") -> Steps[str]:
        """What a sensor really measures, whether or not it reached Home Assistant."""
        rows = self.entries("reading", entity=entity)
        return self._steps(
            ("reading", entity),
            lambda: [(at, str(d["value"])) for at, d in rows],
            before,
        )

    def state(self, entity: str) -> Steps[str | None]:
        """What Home Assistant believes; None before its first start."""
        rows = self.entries("state", entity=entity)
        return self._steps(
            ("state", entity), lambda: [(at, d["new"]) for at, d in rows], None
        )

    def down(self) -> list[Span]:
        """When Home Assistant is not running, which includes the start until its triggers arm."""
        steps = self._steps(
            "ha", lambda: [(at, d["state"]) for at, d in self.entries("ha")], "started"
        )
        return steps.spans(lambda state: state != "started", self.start)

    def fault(self, *names: str) -> list[Span]:
        """When any fault whose name starts with one of `names` was in force."""
        spans = [
            Span(at, min(d["until"], self.end))
            for at, d in self.entries("fault")
            if d["name"].startswith(names)
        ]
        return sorted((s for s in spans if s.seconds > 0), key=lambda s: s.start)

    def acts(self, *names: str) -> list[tuple[float, str, tuple]]:
        """What the person did by hand, as `(time, name, arguments)`; every act without `names`."""
        return [
            (at, d["name"], tuple(d["args"]))
            for at, d in self.entries("act")
            if not names or d["name"] in names
        ]

    def pushes(self, device: str = "phone") -> list[tuple[float, dict[str, Any]]]:
        """The notifications that reached a device."""
        return self.entries("push", device=device)

    def clock(self, moment: float) -> datetime:
        """Local time at `moment`."""
        return datetime.fromtimestamp(moment, ZONE)

    def at_clock(self, hour: int, minute: int = 0) -> list[float]:
        """That local time on every day the trace touches."""
        day = self.clock(self.start).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        found = []
        while day.timestamp() < self.end:
            if day.timestamp() >= self.start:
                found.append(day.timestamp())
            day += timedelta(days=1)
        return found
