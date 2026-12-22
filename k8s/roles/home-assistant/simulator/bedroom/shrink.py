"""Cuts a day that breaks a promise down to the fewest events that still break it."""

from collections.abc import Callable
from dataclasses import replace

from bedroom.day import Day, Event

Breaks = Callable[[Day], float | None]


def shrink(day: Day, breaks: Breaks) -> Day:
    """Return the shortest day found that still breaks the promise.

    Args:
        day: A day for which `breaks` returns a time.
        breaks: Plays a day and returns the minute of its first breach, or None if there is none.
    """
    first = breaks(day)
    if first is None:
        raise ValueError("this day keeps the promise")
    day = replace(day, minutes=min(day.minutes, first + 10))
    day = replace(day, events=tuple(e for e in day.events if e.at < day.minutes))
    # A shorter day plays faster, so this comes before the many plays of `_drop`.
    day = _start_later(day, breaks)
    day = _drop_kinds(day, breaks)
    day = _drop(day, breaks)
    day = _start_later(day, breaks)
    return _whole_minutes(day, breaks)


def _drop_kinds(day: Day, breaks: Breaks) -> Day:
    """Leave out every event of one kind at a time, which clears most of a random day in few plays."""
    for kind in sorted({_kind(e) for e in day.events}):
        fewer = replace(day, events=tuple(e for e in day.events if _kind(e) != kind))
        if breaks(fewer) is not None:
            day = fewer
    return day


def _kind(event: Event) -> tuple[str, str]:
    return event.do, str(event.args[0]) if event.do in ("read", "fault") else ""


def _drop(day: Day, breaks: Breaks) -> Day:
    """Leave out ever smaller runs of events while the promise stays broken."""
    size = max(1, len(day.events) // 2)
    while True:
        index, dropped = 0, False
        while index < len(day.events):
            fewer = replace(day, events=day.events[:index] + day.events[index + size :])
            if breaks(fewer) is not None:
                day, dropped = fewer, True
            else:
                index += size
        if size == 1 and not dropped:
            return day
        size = max(1, size // 2)


def _start_later(day: Day, breaks: Breaks) -> Day:
    """Begin close to the breach, with the events before that at the new start."""
    for hours in (12, 6, 3, 1):
        cut = float(int(day.minutes - hours * 60))
        if cut <= 0:
            continue
        begins = day.begins().timestamp() + cut * 60
        events = tuple(_moved(e, cut) for e in day.events)
        later = Day(day.local(begins), day.minutes - cut, events, day.seed)
        if breaks(later) is not None:
            day = later
    return day


def _moved(event: Event, cut: float) -> Event:
    # An alarm's arguments count from the day's start, so they move with it.
    args = tuple(a - cut for a in event.args) if event.do == "alarms" else event.args
    return Event(max(0.0, round(event.at - cut, 1)), event.do, args)


def _whole_minutes(day: Day, breaks: Breaks) -> Day:
    rounded = replace(
        day, events=tuple(replace(e, at=float(round(e.at))) for e in day.events)
    )
    ordered = [e.at for e in rounded.events] == sorted(e.at for e in rounded.events)
    return rounded if ordered and breaks(rounded) is not None else day
