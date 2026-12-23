"""A day as a list of events, and a generator of random days.

An event is `(minutes from the day's start, what happens, its arguments)`, so a day is plain JSON: a
finding can be stored, shortened and played again. `VOCABULARY` says what can happen.

Every time here is made up. This repository is public, so never put a real one in.
"""

import json
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bedroom.room import AIR, BULBS

VOCABULARY = {
    "go": "the person moves: room, house or out",
    "sleep": "the person falls asleep",
    "wake": "the person wakes",
    "alarms": "the watch's alarms, in minutes from the day's start",
    "dial": "a Tap Dial action, by hand; a second argument repeats it",
    "voice": "a voice command for the lights: on, off or a percentage",
    "scene": "a voice command for a scene",
    "fan_remote": "the fan's own remote sets a level; 0 is off",
    "fan_app": "the dashboard sets the fan to a percentage",
    "tap": "a tap on a notification's button",
    "window": "the window opens or closes: open or shut",
    "bedtime_mode": "the watch's Bedtime mode: on or off",
    "dnd": "the watch's Do Not Disturb: off, priority_only",
    "read": "a sensor's true value changes",
    "outdoors": "the forecast's condition and temperature",
    "sky": "daylight at the window, 0 for closed blinds to 1 for a clear sky",
    "fault": "a fault starts: its name and how many minutes it lasts",
    "restart": "Home Assistant goes down: clean or kill, and for how many minutes",
}
BY_HAND = frozenset({"dial", "voice", "scene", "fan_remote", "fan_app", "tap"})
FAULTS = {
    "lost-reply:<bulb>": "the bulb obeys, and Zigbee2MQTT never hears so",
    "lost-command:<bulb>": "the bulb never hears the command",
    "slow:<bulb>": "the bulb's replies take eight seconds",
    "offline:<source>": "the device reads unavailable; `room.source` names the sources",
    "zigbee": "every Zigbee device is unavailable",
    "presence-drops": "the FP300 does not see the person in the room",
    "presence-sticks": "the FP300 sees someone in an empty room, as with the fan or a dog",
    "watch-frozen": "the watch stops moving its next alarm",
}


CLOCK = "%Y-%m-%d %H:%M"
ZONE = ZoneInfo("America/Chicago")  # `time_zone` in configuration.yaml


def parse(start: str) -> datetime:
    """Read `2027-02-06 17:00` as the house's local time."""
    return datetime.strptime(start, CLOCK).replace(tzinfo=ZONE)


@dataclass(frozen=True)
class Event:
    """One thing that happens, `at` minutes after the day starts."""

    at: float
    do: str
    args: tuple = ()

    def __str__(self) -> str:
        return " ".join([self.do, *(str(a) for a in self.args)])


@dataclass(frozen=True)
class Day:
    """A stretch of time to play. `start` is local time, as `2027-02-06 17:00`."""

    start: str
    minutes: float
    events: tuple[Event, ...]
    seed: int = 0

    def begins(self) -> datetime:
        """The start, in the house's time zone."""
        return parse(self.start)

    @staticmethod
    def local(moment: float) -> str:
        """Write an epoch time as `start` spells one."""
        return datetime.fromtimestamp(moment, ZONE).strftime(CLOCK)

    def lines(self) -> list[str]:
        """The day for a person to read, each event with its local time."""
        start = self.begins().timestamp()
        clocks = [datetime.fromtimestamp(start + e.at * 60, ZONE) for e in self.events]
        return [
            f"{at:%a %H:%M:%S}  {e}" for at, e in zip(clocks, self.events, strict=True)
        ]

    def to_json(self) -> str:
        events = [[e.at, e.do, *e.args] for e in self.events]
        return json.dumps(
            {
                "start": self.start,
                "minutes": self.minutes,
                "seed": self.seed,
                "events": events,
            }
        )

    @classmethod
    def from_json(cls, text: str) -> "Day":
        data = json.loads(text)
        events = tuple(Event(at, do, tuple(args)) for at, do, *args in data["events"])
        return cls(data["start"], data["minutes"], events, data.get("seed", 0))

    @classmethod
    def load(cls, path: Path) -> "Day":
        return cls.from_json(path.read_text())


def day(start: str, hours: float, *events: tuple) -> Day:
    """A day written by hand: each event is `("HH:MM", what, *arguments)`, in order.

    A time earlier than the one before it is on the next date. Do not start between midnight and
    01:30: a first boot reads the empty `bedroom_last_wake` as midnight, so a wake would be running.
    """
    begins = parse(start)
    made, last = [], begins
    for at, do, *args in events:
        hour, minute, *second = map(int, at.split(":"))
        when = last.replace(hour=hour, minute=minute, second=second[0] if second else 0)
        if when < last:
            when += timedelta(days=1)
        last = when
        made.append(Event((when - begins).total_seconds() / 60, do, tuple(args)))
    return Day(start, hours * 60, tuple(made))


# The random generator

EVENING = 17 * 60
SPAN = 28 * 60
PER_DAY = 24 * 60


class _Writer:
    def __init__(self, seed: int):
        self.random = random.Random(seed)
        self.events: list[Event] = []

    def add(self, at: float, do: str, *args: object) -> None:
        if 0 <= at < SPAN:
            self.events.append(Event(round(at, 1), do, args))

    def chance(self, probability: float) -> bool:
        return self.random.random() < probability

    def between(self, low: float, high: float) -> float:
        return self.random.uniform(low, high)

    def pick[T](self, *options: T) -> T:
        return self.random.choice(options)


def random_day(seed: int, faults: float = 1.0) -> Day:
    """A plausible evening, night, morning and day, with faults.

    Args:
        seed: The same seed gives the same day.
        faults: Scales how often faults happen; 0 gives a day on which every device works.
    """
    w = _Writer(seed)
    first = datetime(2027, 1, 1, 17, tzinfo=ZONE) + timedelta(
        days=w.random.randrange(365)
    )
    _weather(w, first)
    bed, up = _person(w, first)
    _air(w, bed, up)
    if faults:
        _faults(w, faults)
    events = tuple(sorted(w.events, key=lambda e: e.at))
    return Day(first.strftime(CLOCK), SPAN, events, seed)


def _weather(w: _Writer, first: datetime) -> None:
    summer = 1 - abs(first.timetuple().tm_yday - 196) / 183
    outside = round(20 + 60 * summer + w.between(-10, 10))
    inside = round(68 + 8 * summer + w.between(-2, 3), 1)
    w.add(0, "outdoors", w.pick("cloudy", "sunny", "rainy"), outside)
    w.add(0, "sky", round(w.between(0, 1), 2))
    w.add(0, "read", AIR + "temperature", inside)
    w.add(0, "read", "sensor.aqara_fp300_temperature", round(inside - 2, 1))
    for _ in range(w.random.randrange(6)):
        w.add(w.between(0, SPAN), "sky", round(w.between(0, 1), 2))
    for _ in range(w.random.randrange(8)):
        warmer = round(inside + w.between(-4, 6), 1)
        w.add(w.between(0, SPAN), "read", AIR + "temperature", warmer)
    if w.chance(0.3):
        at = w.between(0, SPAN)
        w.add(
            at,
            "outdoors",
            w.pick("rainy", "pouring", "sunny"),
            outside + round(w.between(-8, 8)),
        )
    if w.chance(0.2):
        at = w.between(0, SPAN)
        w.add(at, "read", "sensor.outdoor_pm2_5", w.pick(28, 45, 120))
        w.add(at + w.between(60, 400), "read", "sensor.outdoor_pm2_5", 6)


def _person(w: _Writer, first: datetime) -> tuple[float, float]:
    """The person's evening, night and next day; returns when they sleep and when they wake."""
    bed = w.between(4 * 60, 8 * 60)
    at = w.between(1, 60)
    while at < bed - 40:
        at = _visit(w, at, bed - 20)
    w.add(bed - 15, "go", "room")
    _go_to_bed(w, bed)
    midnight = PER_DAY - EVENING
    alarm = midnight + w.random.randrange(5 * 60 + 30, 10 * 60, 5)
    weekend = (first + timedelta(days=1)).weekday() >= 5
    rings = w.chance(0.55 if weekend else 0.8)
    if rings:
        alarms = [alarm]
        if w.chance(0.2):
            alarms.append(alarm + w.random.randrange(10, 120, 5))
        alarms.append(alarm + PER_DAY * w.pick(1, 2, 3))
        w.add(w.between(0, bed - 5), "alarms", *alarms)
        up = alarm + w.pick(-10, 0, 0, 1, 5, 15, 30)
    else:
        up = midnight + w.between(6 * 60, 10 * 60)
    for _ in range(w.pick(0, 0, 1, 1, 2)):
        _night_visit(w, w.between(bed + 60, up - 60))
    w.add(up, "wake")
    if w.chance(0.5):
        w.add(up + w.between(0, 5), "bedtime_mode", "off")
    w.add(up, "dnd", "off")
    if w.chance(0.3):
        _touch(w, up + w.between(0.5, 40))
    at = up + w.between(2, 80)
    w.add(at, "go", "house")
    at += w.between(5, 60)
    if w.chance(0.65):
        w.add(at, "go", "out")
        at += w.between(30, 9 * 60)
        w.add(at, "go", w.pick("house", "house", "room"))
    while at < SPAN - 60:
        at = _visit(w, at + w.between(5, 200), SPAN - 5)
    return bed, up


def _visit(w: _Writer, at: float, latest: float) -> float:
    """Come into the room, perhaps touch something, and leave."""
    leave = max(
        at + 0.5, min(at + w.pick(1, 3, 8, 30, 90, 180) * w.between(0.7, 1.3), latest)
    )
    w.add(at, "go", "room")
    for _ in range(w.pick(0, 0, 1, 1, 2, 3)):
        _touch(w, w.between(at + 0.2, leave))
    if w.chance(0.12):
        opened = w.between(at, leave)
        w.add(opened, "window", "open")
        w.add(opened + w.between(3, 240), "window", "shut")
    w.add(leave, "go", "house")
    return leave + w.between(3, 120)


def _touch(w: _Writer, at: float) -> None:
    """One thing a person does to the room by hand."""
    act: Callable[[], None] = w.pick(
        lambda: w.add(at, "dial", "button_1_press_release"),
        lambda: w.add(at, "dial", "button_1_press_release"),
        lambda: w.add(at, "dial", "button_1_hold_release"),
        lambda: w.add(at, "dial", "button_4_press_release"),
        lambda: w.add(at, "dial", "button_3_hold_release"),
        lambda: w.add(
            at, "dial", w.pick("dial_rotate_right_step", "dial_rotate_left_step"), 3
        ),
        lambda: _dial_the_lights(w, at),
        lambda: w.add(at, "voice", w.pick("on", "off", 20, 50, 80)),
        lambda: w.add(at, "scene", w.pick("bedroom_relax", "bedroom_bright")),
        lambda: w.add(at, "fan_remote", w.random.randrange(10)),
        lambda: w.add(at, "fan_app", w.pick(0, 30, 60, 100)),
    )
    act()


def _dial_the_lights(w: _Writer, at: float) -> None:
    w.add(at, "dial", "button_4_hold_release")
    turn = w.pick("dial_rotate_right_step", "dial_rotate_left_step")
    w.add(at + 0.1, "dial", turn, w.random.randrange(1, 6))


def _go_to_bed(w: _Writer, bed: float) -> None:
    how = w.pick("button", "watch", "both", "just the lights", "nothing")
    if how in ("both", "just the lights"):
        w.add(bed - 6, "dial", "button_1_press_release")
    if how == "button":
        w.add(bed - 5, "dial", "button_2_press_release")
    if how in ("watch", "both"):
        w.add(bed - 4, "bedtime_mode", "on")
    if w.chance(0.6):
        w.add(bed - 3, "dnd", "priority_only")
    w.add(bed, "sleep")


def _night_visit(w: _Writer, at: float) -> None:
    """Get up in the night, perhaps by the nightlight."""
    w.add(at, "wake")
    if w.chance(0.5):
        w.add(at + 0.3, "dial", "button_2_hold_release")
    w.add(at + 1, "go", "house")
    back = at + 1 + w.between(2, 15)
    w.add(back, "go", "room")
    if w.chance(0.4):
        w.add(
            back + 0.5,
            "dial",
            w.pick("button_2_hold_release", "button_1_press_release"),
        )
    w.add(back + 5, "sleep")


def _air(w: _Writer, bed: float, up: float) -> None:
    """Stale air behind a closed door at night, or a spike of something at any time."""
    if w.chance(0.4):
        at = w.between(bed, bed + 180)
        for level in (900, 1150, w.pick(1300, 1600, 2300)):
            w.add(at, "read", AIR + "carbon_dioxide", level)
            at += w.between(10, 60)
        w.add(up + w.between(10, 60), "read", AIR + "carbon_dioxide", 600)
    if w.chance(0.3):
        at = w.between(0, SPAN)
        name, bad, good = w.pick(
            ("pm2_5", 60, 3),
            ("pm2_5", 130, 3),
            ("voc_index", 260, 90),
            ("humidity", 70, 45),
            ("humidity", 20, 45),
            ("temperature", 90, 72),
            ("temperature", 45, 70),
        )
        w.add(at, "read", AIR + name, bad)
        w.add(at + w.pick(2, 12, 60, 300), "read", AIR + name, good)
    if w.chance(0.1):
        battery = w.pick("sensor.aqara_fp300_battery", "sensor.window_sensor_battery")
        w.add(w.between(0, SPAN), "read", battery, 12)


def _faults(w: _Writer, scale: float) -> None:
    def often(probability: float) -> bool:
        return w.chance(min(1.0, probability * scale))

    for _ in range(w.pick(1, 1, 2, 3) if often(0.5) else 0):
        w.add(
            w.between(0, SPAN), "restart", w.pick("clean", "kill"), w.pick(0.5, 2, 10)
        )
    for _ in range(w.pick(1, 2, 4) if often(0.5) else 0):
        kind = w.pick("lost-reply", "lost-reply", "lost-command", "slow")
        w.add(w.between(0, SPAN), "fault", f"{kind}:{w.pick(*BULBS)}", w.pick(1, 5, 20))
    outages = (
        (0.15, f"offline:{w.pick(*BULBS)}"),
        (0.2, "offline:airgradient"),
        (0.1, "offline:fp300"),
        (0.1, "offline:contact"),
        (0.1, "offline:fan"),
        (0.05, "offline:internet"),
        (0.1, "zigbee"),
        (0.3, "presence-drops"),
        (0.2, "presence-sticks"),
        (0.05, "watch-frozen"),
    )
    for probability, name in outages:
        if often(probability):
            w.add(w.between(0, SPAN), "fault", name, w.pick(1, 4, 12, 70))
