"""Each promise of the bedroom simulator, against a day that keeps it and a day that breaks it.

The days are journals written by hand, so no Home Assistant runs here. Every time is made up.
"""

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from bedroom.day import ZONE
from bedroom.room import (
    AIR,
    CONTACT,
    DISPLAY,
    NEXT_ALARM,
    PRESENCE,
    TRACKER,
    WINDOW_LUX,
)
from bedroom.promises.book import RULES
from bedroom.rules import judge
from bedroom.trace import Trace

Row = tuple[str, str, dict[str, Any]]
SLEEP_MODE = "input_boolean.bedroom_sleep_mode"
FAN_MANUAL = "input_boolean.bedroom_fan_manual"
HOT = "threshold_alert_binary_sensor.bedroom_temp_high"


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


ALARM = ("07:00", "alarm", {"at": clock("07:00")})
IN_BED = [
    reads("00:01", NEXT_ALARM, "unavailable"),
    person("00:01", "room", asleep=True),
]
WATCHED = [
    reads("00:01", NEXT_ALARM, datetime(2027, 2, 8, 7, tzinfo=ZONE).isoformat()),
    *IN_BED[1:],
]
IN_THE_ROOM = [person("10:00", "room"), reads("10:00:10", PRESENCE, "on")]

# Each promise: what both days share, what keeps it, and what breaks it.
DAYS: dict[str, tuple[list[Row], list[Row], list[Row]]] = {
    "an_empty_room_goes_dark": (
        [person("10:00", "room"), light("10:01", 40), person("11:00", "house")],
        [light("11:06", 0)],
        [],
    ),
    "the_wake_light_reaches_full": (
        [*WATCHED, light("06:45", 1), light("06:59", 3), ALARM],
        [light("07:29", 98)],
        [],
    ),
    "the_fallback_wake_reaches_full": (
        [*IN_BED, light("05:00", 1)],
        [light("05:45", 92)],
        [light("05:15", 3)],
    ),
    "a_hand_set_level_is_kept": (
        [*IN_THE_ROOM, act("10:05", "voice", 20), light("10:05:02", 20)],
        [light("11:00", 22)],
        [light("11:00", 100)],
    ),
    "lights_put_out_by_hand_stay_out": (
        [person("20:00", "room"), light("20:00", 40)]
        + [act("20:05", "dial", "button_1_press_release"), light("20:05:01", 0)],
        [act("20:30", "dial", "button_1_press_release"), light("20:30:01", 35)],
        [light("20:30:01", 35)],
    ),
    "the_automatic_level_ignores_the_lamps_own_light": (
        [*IN_THE_ROOM, act("20:00", "dial", "button_1_hold_release")],
        [light("20:00:02", 34)],
        [light("20:00:02", 7)],
    ),
    "a_wake_starts_gently": (
        [*WATCHED, ALARM],
        [("06:45", "bulb", {"command": {"state": "ON", "brightness": 3}})],
        [("06:45", "bulb", {"command": {"state": "ON", "brightness": 149}})],
    ),
    "nothing_brightens_the_room_of_a_sleeper": (
        [*WATCHED, light("00:05", 3), ALARM],
        [light("06:50", 9)],
        [light("02:00", 60)],
    ),
    "a_dark_room_lights_for_a_person": (
        [*IN_THE_ROOM, reads("10:00", WINDOW_LUX, 20)],
        [light("10:01", 35)],
        [],
    ),
    "the_bulbs_get_the_level_asked_for": (
        [
            call(
                "10:00",
                "light.turn_on",
                entity_id=["light.bedroom_lights"],
                brightness_pct=20,
            )
        ],
        [("10:00", "bulb", {"command": {"brightness": 51}})],
        [("10:00", "bulb", {"command": {"brightness": 250}})],
    ),
    "bedtime_fades_the_light": (
        [
            person("21:00", "room"),
            light("21:00", 30),
            call("22:00", "script.bedroom_bedtime"),
        ],
        [light(f"22:{m:02}", 30 - m) for m in range(1, 31)],
        [light("22:00:05", 3)],
    ),
    "no_nightlight_by_day": ([light("08:00", 3)], [light("09:01", 40)], []),
    "the_bulbs_agree": ([light("10:00", 40)], [], [light("10:05", 40, 40, 0)]),
    "only_a_hand_sets_manual_off": (
        [state("00:01", "input_boolean.bedroom_manual_off", "off")]
        + [state("10:00:01", "input_boolean.bedroom_manual_off", "on")],
        [act("10:00", "voice", "off")],
        [],
    ),
    "leaving_home_turns_things_off": (
        [
            light("10:00", 40),
            reads("11:00", TRACKER, "not_home"),
            reads("15:00", TRACKER, "home"),
        ],
        [light("11:10", 0)],
        [],
    ),
    "someone_in_an_empty_house_raises_an_alarm": (
        [reads("11:00", TRACKER, "not_home"), reads("12:00", PRESENCE, "on")],
        [push("12:00:31", "unexpected_occupancy", "Motion")],
        [],
    ),
    "a_crossed_limit_always_alerts": (
        [reads("10:00", AIR + "temperature", 95), *restart("09:59", "10:01")],
        [push("10:06", HOT, "Bedroom temp is 95")],
        [],
    ),
    "an_alert_comes_once": (
        [
            reads("10:00", AIR + "temperature", 95),
            push("10:06", HOT, "Bedroom temp is 95"),
        ],
        [],
        [push("10:30", HOT, "Bedroom temp is 95")],
    ),
    "a_dead_device_is_reported": (
        [fault("10:00", "offline:fan", "10:30")],
        [push("10:05", "sensor_offline_binary_sensor.tower_fan_offline", "offline")]
        + [push("10:30:05", "sensor_offline_binary_sensor.tower_fan_offline", "back")],
        [push("10:05", "sensor_offline_binary_sensor.tower_fan_offline", "offline")],
    ),
    "the_window_reminder_is_true": (
        [reads("10:00", CONTACT, "on"), reads("10:30", CONTACT, "off")],
        [
            push(
                "10:15",
                "window_left_open",
                "open 15 minutes",
                title="Window still open",
            )
        ],
        [],
    ),
    "a_window_message_names_the_right_cause": (
        [push("10:00", "window_advice", "Air's stale (CO₂ 1200 ppm)")],
        [reads("09:50", AIR + "carbon_dioxide", 1200)],
        [reads("09:50", AIR + "carbon_dioxide", 500)],
    ),
    "the_bedtime_prompt_comes": (
        [person("19:00", "room"), reads("19:00", PRESENCE, "on")],
        [push("20:00", "bedtime_prompt", "Tap to start")],
        [],
    ),
    "alerts_are_silent_during_sleep": (
        [state("22:00", SLEEP_MODE, "on")],
        [push("23:00", "x", "quiet", importance="low")],
        [push("23:00", "x", "loud")],
    ),
    "only_a_hand_sets_the_fan_override": (
        [state("00:01", FAN_MANUAL, "off"), state("10:00:06", FAN_MANUAL, "on")],
        [act("10:00", "fan_remote", 5)],
        [],
    ),
    "a_hand_set_fan_is_kept": (
        [act("10:00", "fan_remote", 5), fan("10:00", 5)],
        [act("11:00", "dial", "button_4_press_release"), fan("11:00", 2)],
        [fan("11:00", 2)],
    ),
    "the_fan_hums_through_the_night": (
        [state("22:00", SLEEP_MODE, "on")],
        [fan("22:00:01", 2)],
        [],
    ),
    "the_purifier_follows_the_person": (
        [
            *IN_THE_ROOM,
            ("10:00:10", "plug", {"on": True}),
            reads("11:00", PRESENCE, "off"),
        ],
        [("11:05", "plug", {"on": False})],
        [],
    ),
    "the_display_sleeps_too": (
        [state("21:00", DISPLAY, "playing"), state("22:00", SLEEP_MODE, "on")],
        [state("22:00:02", DISPLAY, "off")],
        [],
    ),
    "no_automation_fails": (
        [],
        [
            (
                "10:00",
                "log",
                {"logger": "homeassistant.components.cast", "message": "no device"},
            )
        ],
        [
            (
                "10:00",
                "log",
                {
                    "logger": "homeassistant.components.automation.x",
                    "message": "failed",
                },
            )
        ],
    ),
}


def test_every_promise_has_a_day_that_breaks_it() -> None:
    assert DAYS.keys() == RULES.keys()


@pytest.mark.parametrize("name", DAYS)
def test_a_day_that_keeps_the_promise_is_clean(name: str) -> None:
    shared, kept, _ = DAYS[name]
    assert judge(day(*shared, *kept), name) == []


@pytest.mark.parametrize("name", DAYS)
def test_a_day_that_breaks_the_promise_is_flagged(name: str) -> None:
    shared, _, broken = DAYS[name]
    assert {b.rule for b in judge(day(*shared, *broken), name)} == {name}


# A behaviour the operator accepted, or a day that proves nothing, is no breach.
EXCUSED: dict[str, Callable[[], tuple[str, list[Row]]]] = {
    "the FP300 is held by the running fan": lambda: (
        "an_empty_room_goes_dark",
        [
            *DAYS["an_empty_room_goes_dark"][0],
            fault("11:00", "presence-sticks", "23:59"),
        ],
    ),
    "a second alarm rings while the first one's ramp runs": lambda: (
        "the_wake_light_reaches_full",
        [
            *DAYS["the_wake_light_reaches_full"][0],
            light("07:29", 98),
            ("07:25", "alarm", {"at": clock("07:25")}),
        ],
    ),
    "the person wakes in a dark room and stays in bed": lambda: (
        "a_dark_room_lights_for_a_person",
        [*IN_BED, reads("00:01", PRESENCE, "on"), person("08:00", "room")],
    ),
    "the person sets the light from outside the room": lambda: (
        "a_hand_set_level_is_kept",
        [
            person("10:00", "house"),
            act("10:05", "voice", 20),
            light("10:05:02", 20),
            light("10:12", 0),
        ],
    ),
    "the person lights the empty room by voice": lambda: (
        "an_empty_room_goes_dark",
        [person("10:00", "house"), act("10:05", "voice", 40), light("10:05:01", 40)],
    ),
    "the dial turns the lights while the fan stands still": lambda: (
        "a_hand_set_fan_is_kept",
        [act("10:00", "dial", "dial_rotate_left_step"), fan("11:00", 4)],
    ),
    "the person dims the wake light": lambda: (
        "the_wake_light_reaches_full",
        [*DAYS["the_wake_light_reaches_full"][0], act("07:05", "voice", "off")],
    ),
    "Home Assistant went down while the person was leaving": lambda: (
        "leaving_home_turns_things_off",
        [*DAYS["leaving_home_turns_things_off"][0], *restart("11:05", "11:06")],
    ),
    "an unclean restart forgets an alert it sent": lambda: (
        "an_alert_comes_once",
        [
            *DAYS["an_alert_comes_once"][0],
            ("10:10", "ha", {"state": "killed"}),
            push("10:12", HOT, "Bedroom temp is 95"),
        ],
    ),
    "the phone has no internet": lambda: (
        "a_crossed_limit_always_alerts",
        [
            *DAYS["a_crossed_limit_always_alerts"][0],
            fault("09:00", "offline:internet", "23:59"),
        ],
    ),
}


@pytest.mark.parametrize("why", EXCUSED)
def test_an_accepted_behaviour_is_clean(why: str) -> None:
    name, rows = EXCUSED[why]()
    assert judge(day(*rows), name) == []
