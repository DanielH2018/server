"""Each promise of the bedroom simulator, against a day that keeps it and a day that breaks it.

The days are journals written by hand, so no Home Assistant runs here. Every time is made up.
"""

from datetime import datetime

import pytest
from _bedroom_journal import (
    Row,
    act,
    call,
    clock,
    day,
    fan,
    fault,
    light,
    person,
    push,
    reads,
    restart,
    state,
)
from bedroom.day import ZONE
from bedroom.room import (
    AIR,
    BULBS,
    CONTACT,
    NEXT_ALARM,
    PRESENCE,
    TRACKER,
    WINDOW_LUX,
)
from bedroom.promises.book import RULES
from bedroom.rules import judge

SLEEP_MODE = "input_boolean.bedroom_sleep_mode"
FAN_MANUAL = "input_boolean.bedroom_fan_manual"
HOT = "threshold_alert_binary_sensor.bedroom_temp_high"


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
    "a_tap_on_sleep_puts_the_lights_out": (
        [*IN_THE_ROOM, light("22:00", 35)]
        + [act("22:05", "dial", "button_2_press_release"), light("22:05:20", 0)],
        [act("23:00", "dial", "button_2_hold_release"), light("23:00:01", 3)],
        [light("23:00:01", 3)],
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
        [light("01:00", 0), light("01:30", 35), light("06:50", 9)],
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
        [push("12:05:30", "unexpected_occupancy", "Motion")],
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


# The other ways to break a promise that makes more than one claim.
BROKEN_TOO: dict[str, tuple[str, list[Row]]] = {
    "a room left during the wake stays lit past the half hour after it": (
        "an_empty_room_goes_dark",
        [*IN_BED, ALARM, light("07:29", 98), person("07:10", "house")]
        + [light("08:05", 0)],
    ),
    "the light is already bright when the alarm rings": (
        "the_wake_light_reaches_full",
        [*WATCHED, light("06:45", 60), ALARM, light("07:29", 98)],
    ),
    "a level asked for by voice never arrives": (
        "a_hand_set_level_is_kept",
        [*IN_THE_ROOM, act("10:05", "voice", 20), light("10:05:02", 80)],
    ),
    "the wake light overrules a level the person dimmed it to": (
        "a_hand_set_level_is_kept",
        [*IN_BED, light("07:20", 16), ALARM, act("07:20:30", "voice", 8)]
        + [light("07:20:31", 8), light("07:22", 18)],
    ),
    "the 09:00 reset relights a room put dark in a running wake light": (
        "lights_put_out_by_hand_stay_out",
        [*IN_BED, ("09:00", "alarm", {"at": clock("09:00")}), light("08:46", 1)]
        + [act("08:50", "dial", "button_1_press_release"), light("08:50:01", 0)]
        + [light("09:00:01", 35)],
    ),
    "a tap on Sleep leaves the nightlight on": (
        "a_tap_on_sleep_puts_the_lights_out",
        [*IN_THE_ROOM, light("22:00", 35), light("22:05:20", 3)]
        + [act("22:05", "dial", "button_2_press_release")],
    ),
    "a bulb that rejoins during the fade keeps the lights on": (
        "a_tap_on_sleep_puts_the_lights_out",
        [*IN_THE_ROOM, light("22:00", 35), light("22:05:20", 3)]
        + [fault("22:03", f"offline:{BULBS[0]}", "22:05:06")]
        + [act("22:05", "dial", "button_2_press_release")],
    ),
    "the room is still lit after the bedtime fade": (
        "bedtime_fades_the_light",
        [*DAYS["bedtime_fades_the_light"][0], light("22:20", 25)],
    ),
    "the fan runs on in an empty house": (
        "leaving_home_turns_things_off",
        [
            fan("10:00", 5),
            reads("11:00", TRACKER, "not_home"),
            reads("15:00", TRACKER, "home"),
        ],
    ),
    "an old off silences the fan for the night": (
        "the_fan_hums_through_the_night",
        [fan("15:00", 2), act("18:00", "dial", "button_3_hold_release")]
        + [fan("18:00", 0), state("18:00", FAN_MANUAL, "on")]
        + [state("20:00", SLEEP_MODE, "off"), state("22:00", SLEEP_MODE, "on")],
    ),
    "an off from a nap silences the fan for the night": (
        "the_fan_hums_through_the_night",
        [fan("10:00", 2), state("10:00", SLEEP_MODE, "off")]
        + [state("13:00", SLEEP_MODE, "on"), fan("13:10", 0)]
        + [act("13:10", "dial", "button_3_hold_release")]
        + [state("13:10", FAN_MANUAL, "on"), state("14:00", SLEEP_MODE, "off")]
        + [state("22:00", SLEEP_MODE, "on")],
    ),
    "a second Sleep in one night ends an off that held": (
        "a_hand_set_fan_is_kept",
        [fan("15:00", 2), act("20:50", "dial", "button_3_hold_release")]
        + [fan("20:50", 0), state("20:00", SLEEP_MODE, "off")]
        + [state("21:00", SLEEP_MODE, "on"), state("22:30", SLEEP_MODE, "off")]
        + [state("22:35", SLEEP_MODE, "on"), fan("22:35:06", 2)],
    ),
    "a device dies and nothing says so": (
        "a_dead_device_is_reported",
        DAYS["a_dead_device_is_reported"][0],
    ),
    "one open window is mentioned twice": (
        "the_window_reminder_is_true",
        [
            *DAYS["the_window_reminder_is_true"][0],
            *DAYS["the_window_reminder_is_true"][1],
            push("10:25", "window_left_open", "open", title="Window still open"),
        ],
    ),
    "a shut window is said to be open": (
        "the_window_reminder_is_true",
        [push("10:15", "window_left_open", "open", title="Window still open")],
    ),
    "a window is said to be shut again after no reminder": (
        "the_window_reminder_is_true",
        [push("10:15", "window_left_open", "shut", title="Window closed")],
    ),
    "clean outdoor air is blamed": (
        "a_window_message_names_the_right_cause",
        [
            reads("09:50", "sensor.outdoor_pm2_5", 6),
            push("10:00", "window_close_advice", "Outdoor air went bad (PM2.5 6)"),
        ],
    ),
    "nobody is asked about bedtime nine hours before the alarm": (
        "the_bedtime_prompt_comes",
        [
            reads("19:00", NEXT_ALARM, datetime(2027, 2, 9, 7, tzinfo=ZONE)),
            person("21:00", "room"),
            reads("21:00", PRESENCE, "on"),
        ],
    ),
}


@pytest.mark.parametrize("how", BROKEN_TOO)
def test_each_other_way_to_break_a_promise_is_flagged(how: str) -> None:
    name, rows = BROKEN_TOO[how]
    assert len(judge(day(*rows), name)) == 1
