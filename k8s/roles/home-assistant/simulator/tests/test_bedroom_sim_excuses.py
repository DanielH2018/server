"""What the bedroom simulator's promises leave out: behaviour that is accepted, and days that prove nothing."""

from collections.abc import Callable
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
from bedroom.room import AIR, BULBS, NEXT_ALARM, PRESENCE, TRACKER
from bedroom.rules import judge
from test_bedroom_sim_rules import (
    ALARM,
    DAYS,
    FAN_MANUAL,
    HOT,
    IN_BED,
    IN_THE_ROOM,
    SLEEP_MODE,
    WATCHED,
)

# A behaviour the operator accepted, or a day that proves nothing, is no breach.
EXCUSED: dict[str, Callable[[], tuple[str, list[Row]]]] = {
    "the FP300 is held by the running fan": lambda: (
        "an_empty_room_goes_dark",
        [
            *DAYS["an_empty_room_goes_dark"][0],
            fault("11:00", "presence-sticks", "23:59"),
        ],
    ),
    "a room left during the wake goes dark half an hour after it": lambda: (
        "an_empty_room_goes_dark",
        [*IN_BED, ALARM, light("07:29", 98), person("07:10", "house")]
        + [light("08:01", 0)],
    ),
    "the wake light passes a brighter level the person set": lambda: (
        "a_hand_set_level_is_kept",
        [*IN_BED, light("07:05", 7), ALARM, act("07:05:30", "voice", 20)]
        + [light("07:05:31", 20), light("07:22", 26)],
    ),
    "a second alarm rings while the first one's ramp runs": lambda: (
        "the_wake_light_reaches_full",
        [
            *DAYS["the_wake_light_reaches_full"][0],
            light("07:20", 60),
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
    "the 09:00 reset ends an override from a wake light that is over": lambda: (
        "lights_put_out_by_hand_stay_out",
        [
            *IN_BED,
            ("08:20", "alarm", {"at": clock("08:20")}),
            ("08:40", "alarm", {"at": clock("08:40")}),
            light("08:05", 1),
            act("08:30", "dial", "button_1_press_release"),
            light("08:30:01", 0),
            light("09:01", 35),
        ],
    ),
    "a late alarm is cancelled, which ends the night": lambda: (
        "lights_put_out_by_hand_stay_out",
        [
            *IN_BED[1:],
            reads("00:01", NEXT_ALARM, datetime(2027, 2, 8, 10, 30, tzinfo=ZONE)),
            light("08:30", 35),
            act("08:50", "dial", "button_1_press_release"),
            light("08:50:01", 0),
            reads("09:10", NEXT_ALARM, "unavailable"),
            light("09:20", 35),
        ],
    ),
    "a bulb is off the mesh when the Sleep tap turns the lights off": lambda: (
        "a_tap_on_sleep_puts_the_lights_out",
        [
            person("22:00", "room"),
            light("22:00", 35),
            fault("22:03", f"offline:{BULBS[0]}", "22:06"),
            act("22:05", "dial", "button_2_press_release"),
            light("22:05:20", 35, 0, 0),
        ],
    ),
    "a tap on Sleep comes before the next wake light": lambda: (
        "a_tap_on_sleep_puts_the_lights_out",
        [
            *IN_BED,
            ALARM,
            light("06:00", 35),
            act("06:20", "dial", "button_2_press_release"),
            light("06:20:20", 0),
            light("06:45", 1),
        ],
    ),
    "the watch's Bedtime mode follows a tap on Sleep": lambda: (
        "bedtime_fades_the_light",
        [
            person("21:00", "room"),
            light("21:00", 30),
            act("22:00", "dial", "button_2_press_release"),
            call("22:00", "script.bedroom_bedtime", lights_out=True),
            call("22:00:10", "script.bedroom_bedtime"),
            light("22:00:21", 0),
        ],
    ),
    "the person lights the empty room by voice": lambda: (
        "an_empty_room_goes_dark",
        [person("10:00", "house"), act("10:05", "voice", 40), light("10:05:01", 40)],
    ),
    "the FP300 misses the person who asks for light and then leaves": lambda: (
        "an_empty_room_goes_dark",
        [
            person("10:00", "room"),
            act("10:05", "voice", 40),
            light("10:05:01", 40),
            person("10:30", "house"),
        ],
    ),
    "the person starts the fan from outside the house": lambda: (
        "a_hand_set_fan_is_kept",
        [
            reads("10:00", TRACKER, "not_home"),
            act("10:05", "fan_app", 100),
            fan("10:05", 9),
            fan("10:30", 0),
        ],
    ),
    "Sleep ends an old off on the fan": lambda: (
        "a_hand_set_fan_is_kept",
        [
            fan("15:00", 2),
            act("18:00", "dial", "button_3_hold_release"),
            fan("18:00", 0),
            state("20:00", SLEEP_MODE, "off"),
            state("22:00", SLEEP_MODE, "on"),
            fan("22:00:06", 2),
        ],
    ),
    "Sleep ends an off from a nap": lambda: (
        "a_hand_set_fan_is_kept",
        [
            fan("10:00", 2),
            state("13:00", SLEEP_MODE, "on"),
            act("13:10", "dial", "button_3_hold_release"),
            fan("13:10", 0),
            state("14:00", SLEEP_MODE, "off"),
            state("22:00", SLEEP_MODE, "on"),
            fan("22:00:06", 2),
        ],
    ),
    "a new off holds the fan still through the night": lambda: (
        "the_fan_hums_through_the_night",
        [
            fan("15:00", 2),
            state("20:00", SLEEP_MODE, "off"),
            act("21:50", "dial", "button_3_hold_release"),
            fan("21:50", 0),
            state("21:50", FAN_MANUAL, "on"),
            state("22:00", SLEEP_MODE, "on"),
        ],
    ),
    "an off that held at Sleep holds when Sleep starts again": lambda: (
        "the_fan_hums_through_the_night",
        [
            fan("15:00", 2),
            state("20:00", SLEEP_MODE, "off"),
            act("20:50", "dial", "button_3_hold_release"),
            fan("20:50", 0),
            state("20:50", FAN_MANUAL, "on"),
            state("21:00", SLEEP_MODE, "on"),
            state("22:30", SLEEP_MODE, "off"),
            state("22:35", SLEEP_MODE, "on"),
        ],
    ),
    "a late alarm puts the wind-down after midnight": lambda: (
        "the_bedtime_prompt_comes",
        [
            reads("19:00", NEXT_ALARM, datetime(2027, 2, 9, 9, 30, tzinfo=ZONE)),
            *DAYS["the_bedtime_prompt_comes"][0],
        ],
    ),
    "a second wake opens while the lights are still at full": lambda: (
        "a_wake_starts_gently",
        [
            *DAYS["a_wake_starts_gently"][0],
            light("06:30", 100),
            ("06:45", "bulb", {"command": {"state": "ON", "brightness": 255}}),
        ],
    ),
    "the person turns the dial right after a voice level": lambda: (
        "a_hand_set_level_is_kept",
        [
            *IN_THE_ROOM,
            act("10:05", "voice", 20),
            act("10:05:06", "dial", "dial_rotate_right_step"),
            light("10:05:07", 32),
        ],
    ),
    "Adaptive Lighting takes over a hand-set level when the ramp ends": lambda: (
        "a_hand_set_level_is_kept",
        [
            *WATCHED,
            ALARM,
            person("07:05", "room"),
            act("07:20", "voice", 80),
            light("07:20:02", 80),
            light("07:30:01", 60),
        ],
    ),
    "the bedtime prompt's button starts the fade": lambda: (
        "a_hand_set_level_is_kept",
        [
            person("18:00", "room"),
            light("18:01", 35),
            act("22:00", "tap", "BEDROOM_START_BEDTIME"),
            light("22:05", 30),
            light("22:30", 3),
        ],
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
    "the phone comes home before the occupancy alarm's wait is over": lambda: (
        "someone_in_an_empty_house_raises_an_alarm",
        [
            *DAYS["someone_in_an_empty_house_raises_an_alarm"][0],
            reads("12:03", TRACKER, "home"),
        ],
    ),
    "the room empties before the occupancy alarm's wait is over": lambda: (
        "someone_in_an_empty_house_raises_an_alarm",
        [
            *DAYS["someone_in_an_empty_house_raises_an_alarm"][0],
            reads("12:03", PRESENCE, "off"),
        ],
    ),
    "VOC is high but not severe": lambda: (
        "a_crossed_limit_always_alerts",
        [reads("10:00", AIR + "voc_index", 260)],
    ),
    "CO2 is high but not severe": lambda: (
        "a_crossed_limit_always_alerts",
        [reads("10:00", AIR + "carbon_dioxide", 1300)],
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
