"""Rows for a played day written by hand: `day(person("10:00", "room"), light("10:01", 40))`."""

from datetime import datetime
from typing import Any

from bedroom.day import ZONE
from bedroom.trace import Trace

Row = tuple[str, str, dict[str, Any]]


def clock(text: str) -> float:
    """Epoch time of `HH:MM[:SS]` on a Monday."""
    hour, minute, *second = map(int, text.split(":"))
    second = second[0] if second else 0
    return datetime(2027, 2, 8, hour, minute, second, tzinfo=ZONE).timestamp()


def day(*rows: Row) -> Trace:
    journal = sorted(
        ((clock(at), kind, details) for at, kind, details in rows), key=lambda e: e[0]
    )
    return Trace(journal, clock("00:00"), clock("23:59"))


def person(at: str, place: str, asleep: bool = False) -> Row:
    return at, "person", {"place": place, "asleep": asleep}


def light(at: str, percent: float, *others: float) -> Row:
    bulbs = [percent, *(others or (percent, percent))]
    return at, "level", {"mean": sum(bulbs) / 3, "bulbs": bulbs}


def reads(at: str, entity: str, value: object) -> Row:
    return at, "reading", {"entity": entity, "value": str(value)}


def state(at: str, entity: str, value: str) -> Row:
    return at, "state", {"entity": entity, "new": value, "attributes": {}}


def act(at: str, name: str, *args: object) -> Row:
    return at, "act", {"name": name, "args": list(args)}


def push(at: str, tag: str, message: str, **more: str) -> Row:
    data = {"tag": tag, "importance": more.pop("importance", "default")}
    return (
        at,
        "push",
        {
            "device": "phone",
            "title": more.pop("title", ""),
            "message": message,
            "data": data,
        },
    )


def call(at: str, service: str, **data: object) -> Row:
    return at, "call", {"service": service, "data": data}


def fault(at: str, name: str, until: str) -> Row:
    return at, "fault", {"name": name, "until": clock(until)}


def fan(at: str, level: int) -> Row:
    return at, "fan", {"on": level > 0, "level": level}


def restart(down: str, up: str) -> list[Row]:
    return [(down, "ha", {"state": "stopped"}), (up, "ha", {"state": "started"})]
