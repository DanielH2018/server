"""Faults with an issue, as days the simulator must fail.

Each names a commit that has the fault. `bedroom_sim.py known` plays them there, which is how we know
the simulator can see a fault at all, and in the working tree, which shows whether it is fixed.
"""

from dataclasses import dataclass

from bedroom.day import Day, day
from bedroom.room import AIR, BULBS

RIGHT = BULBS[1]
SATURDAY, MONDAY = "2027-02-06", "2027-02-08"
BEFORE_WAKE_FIX = "b12ac1c11^"
BEFORE_LEVEL_FIX = "9558d1485^"
BEFORE_OUTAGE_FIX = "2d4ea04ab^"
WHEN_WRITTEN = "ef4287de6"
WHEN_FOUND = "c65abb615"
BEFORE_LATE_ALARM_FIX = "02bd5a047"
BEFORE_OLD_OFF_FIX = "0c57a7a6b"


@dataclass(frozen=True)
class Known:
    """One known fault: the day that shows it, and the rule that must catch it."""

    issue: int
    what: str
    ref: str
    rule: str
    day: Day


def _minutes(hours: float) -> float:
    return hours * 60


KNOWN = (
    Known(
        12957,
        "the weekend wake light stops at 3%",
        BEFORE_WAKE_FIX,
        "the_wake_light_reaches_full",
        day(
            f"{SATURDAY} 04:00",
            4,
            ("04:00", "go", "room"),
            ("04:00", "sleep"),
            ("04:00", "alarms", _minutes(2.5), _minutes(50)),
        ),
    ),
    Known(
        12958,
        "Adaptive Lighting replaces the level of a turn-on",
        BEFORE_LEVEL_FIX,
        "the_bulbs_get_the_level_asked_for",
        day(f"{MONDAY} 15:00", 1, ("15:00", "sky", 0.0), ("15:10", "go", "room")),
    ),
    Known(
        12958,
        "a light dimmed after the wake ramp goes back to full",
        BEFORE_LEVEL_FIX,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 05:00",
            4,
            ("05:00", "go", "room"),
            ("05:00", "sleep"),
            ("05:00", "alarms", _minutes(1.5), _minutes(25.5)),
            ("06:31", "wake"),
            ("07:05", "voice", 20),
        ),
    ),
    Known(
        12958,
        "the bedtime fade is cut short",
        BEFORE_LEVEL_FIX,
        "bedtime_fades_the_light",
        day(
            f"{MONDAY} 21:00",
            2,
            ("21:00", "go", "room"),
            ("21:10", "scene", "bedroom_bright"),
            ("21:20", "bedtime_mode", "on"),
        ),
    ),
    Known(
        12959,
        "a limit crossed during a restart raises no alert",
        BEFORE_OUTAGE_FIX,
        "a_crossed_limit_always_alerts",
        day(
            f"{MONDAY} 10:00",
            1,
            ("10:05", "restart", "clean", 2),
            ("10:06", "read", AIR + "temperature", 95),
        ),
    ),
    Known(
        12959,
        "a limit crossed during a sensor dropout raises no alert",
        BEFORE_OUTAGE_FIX,
        "a_crossed_limit_always_alerts",
        day(
            f"{MONDAY} 10:00",
            1,
            ("10:05", "fault", "offline:airgradient", 4),
            ("10:06", "read", AIR + "carbon_dioxide", 2500),
        ),
    ),
    Known(
        12961,
        "the window is said to be shut again after a sensor outage",
        BEFORE_OUTAGE_FIX,
        "the_window_reminder_is_true",
        day(f"{MONDAY} 10:00", 1, ("10:05", "fault", "offline:contact", 20)),
    ),
    Known(
        12963,
        "bedtime sets no fan level while the AirGradient is out",
        BEFORE_OUTAGE_FIX,
        "the_fan_hums_through_the_night",
        day(
            f"{MONDAY} 21:00",
            2,
            ("21:00", "go", "room"),
            ("21:05", "fault", "offline:airgradient", 100),
            ("21:20", "bedtime_mode", "on"),
        ),
    ),
    Known(
        12963,
        "the purifier runs on in an empty room while the AirGradient is out",
        BEFORE_OUTAGE_FIX,
        "the_purifier_follows_the_person",
        day(
            f"{MONDAY} 10:00",
            2,
            ("10:00", "go", "room"),
            ("10:05", "fault", "offline:airgradient", 100),
            ("10:10", "go", "house"),
        ),
    ),
    Known(
        12960,
        "a lost reply to off relights the empty room",
        BEFORE_LEVEL_FIX,
        "an_empty_room_goes_dark",
        day(
            f"{MONDAY} 18:00",
            1,
            ("18:01", "go", "room"),
            ("18:07", "fault", f"lost-reply:{RIGHT}", 8),
            ("18:07:30", "go", "house"),
        ),
    ),
    Known(
        12960,
        "a lost reply to off leaves the next arrival in the dark",
        WHEN_WRITTEN,
        "a_dark_room_lights_for_a_person",
        day(
            f"{MONDAY} 01:00",
            1,
            ("01:01", "go", "room"),
            ("01:07", "fault", f"lost-reply:{RIGHT}", 8),
            ("01:07:30", "go", "house"),
            ("01:30", "go", "room"),
        ),
    ),
    Known(
        12962,
        "the away shut-off reads as a manual fan change",
        WHEN_WRITTEN,
        "only_a_hand_sets_the_fan_override",
        day(
            f"{MONDAY} 10:00",
            1,
            ("10:00", "read", AIR + "temperature", 78),
            ("10:05", "go", "out"),
        ),
    ),
    Known(
        12962,
        "no bedtime prompt when the next alarm is not tomorrow",
        WHEN_WRITTEN,
        "the_bedtime_prompt_comes",
        day(
            f"{MONDAY} 19:00",
            2,
            ("19:00", "go", "room"),
            ("19:00", "alarms", _minutes(24 * 2 + 11)),
        ),
    ),
    Known(
        12962,
        "a window message blames CO2 for a VOC reading",
        WHEN_WRITTEN,
        "a_window_message_names_the_right_cause",
        day(
            f"{MONDAY} 10:00",
            1,
            ("10:00", "outdoors", "cloudy", 65),
            ("10:05", "read", AIR + "voc_index", 300),
        ),
    ),
    Known(
        12968,
        "a second alarm the same morning stalls the first wake",
        WHEN_WRITTEN,
        "the_wake_light_reaches_full",
        day(
            f"{MONDAY} 04:00",
            4,
            ("04:00", "go", "room"),
            ("04:00", "sleep"),
            ("04:00", "alarms", _minutes(2), _minutes(3.5)),
        ),
    ),
    Known(
        12979,
        "a restart hands a lit room to Adaptive Lighting",
        WHEN_WRITTEN,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 12:00",
            1,
            ("12:00", "go", "room"),
            ("12:05", "voice", 45),
            ("12:20", "restart", "clean", 1),
        ),
    ),
    Known(
        12597,
        "a bulb that missed a command stays different from its peers",
        WHEN_WRITTEN,
        "the_bulbs_agree",
        day(
            f"{MONDAY} 18:00",
            1,
            ("18:01", "go", "room"),
            ("18:05", "fault", f"lost-command:{RIGHT}", 1),
            ("18:05:10", "scene", "bedroom_bright"),
        ),
    ),
    Known(
        13063,
        "leaving during the wake ramp leaves the lights on",
        WHEN_FOUND,
        "an_empty_room_goes_dark",
        day(
            f"{MONDAY} 06:30",
            3,
            ("06:30", "go", "room"),
            ("06:30", "sleep"),
            ("06:30", "alarms", 30.0),
            ("07:05", "wake"),
            ("07:10", "go", "house"),
        ),
    ),
    Known(
        13064,
        "the wake ramp overrules a level set by hand",
        WHEN_FOUND,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 06:30",
            1.5,
            ("06:30", "go", "room"),
            ("06:30", "alarms", 30.0),
            ("07:05", "scene", "bedroom_bright"),
        ),
    ),
    Known(
        13064,
        "the wake ramp overrules a dimmer level",
        WHEN_FOUND,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 06:30",
            1.5,
            ("06:30", "go", "room"),
            ("06:30", "alarms", 30.0),
            ("07:20:30", "voice", 8),
        ),
    ),
    Known(
        13064,
        "the wake ramp overrules the dial",
        WHEN_FOUND,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 06:30",
            1.5,
            ("06:30", "go", "room"),
            ("06:30", "alarms", 30.0),
            ("07:21:20", "dial", "button_4_hold_release"),
            ("07:21:30", "dial", "dial_rotate_left_step"),
        ),
    ),
    Known(
        13065,
        "an alert flashes red over a sleeper under the nightlight",
        WHEN_FOUND,
        "nothing_brightens_the_room_of_a_sleeper",
        day(
            f"{MONDAY} 02:00",
            1,
            ("02:00", "go", "room"),
            ("02:02", "bedtime_mode", "on"),
            ("02:05", "sleep"),
            ("02:20", "read", AIR + "carbon_dioxide", 1300),
        ),
    ),
    Known(
        13065,
        "an alert cuts the bedtime fade short",
        WHEN_FOUND,
        "bedtime_fades_the_light",
        day(
            f"{MONDAY} 21:00",
            1,
            ("21:00", "go", "room"),
            ("21:05", "bedtime_mode", "on"),
            ("21:10", "read", AIR + "carbon_dioxide", 1300),
        ),
    ),
    Known(
        13066,
        "a hold on button 1 dims a lit room",
        WHEN_FOUND,
        "the_automatic_level_ignores_the_lamps_own_light",
        day(
            f"{MONDAY} 19:00",
            0.5,
            ("19:00", "go", "room"),
            ("19:10", "dial", "button_1_hold_release"),
        ),
    ),
    Known(
        13067,
        "a reply to off lost for longer than the retries leaves the next arrival in the dark",
        WHEN_FOUND,
        "a_dark_room_lights_for_a_person",
        day(
            f"{MONDAY} 19:00",
            1,
            ("19:00", "go", "room"),
            ("19:10", "fault", f"lost-reply:{BULBS[0]}", 20),
            ("19:12", "go", "house"),
            ("19:25", "go", "room"),
        ),
    ),
    Known(
        13067,
        "a nightlight from the small hours lasts into the day",
        WHEN_FOUND,
        "no_nightlight_by_day",
        day(f"{SATURDAY} 03:30", 6.5, ("04:30", "go", "room")),
    ),
    Known(
        13067,
        "a wake after a Zigbee outage opens with a flash",
        WHEN_FOUND,
        "a_wake_starts_gently",
        day(
            f"{MONDAY} 04:30",
            1.5,
            ("04:30", "go", "room"),
            ("04:30", "alarms", 70.0),
            ("04:35", "bedtime_mode", "on"),
            ("04:40", "sleep"),
            ("04:45", "fault", "zigbee", 20),
        ),
    ),
    Known(
        13067,
        "a restart soon after a wake takes a hand-set light to full",
        WHEN_FOUND,
        "a_hand_set_level_is_kept",
        day(
            f"{MONDAY} 08:33",
            2,
            ("08:33", "go", "room"),
            ("08:33", "sleep"),
            ("08:33", "alarms", 37.0),
            ("09:20", "wake"),
            ("09:43", "restart", "kill", 10),
            ("09:53:30", "voice", 45),
        ),
    ),
    Known(
        13067,
        "on a bright morning the blip flashes over a sleeper",
        WHEN_FOUND,
        "nothing_brightens_the_room_of_a_sleeper",
        day(
            "2027-06-08 23:00",
            9.5,
            ("23:00", "sky", 0.9),
            ("23:00", "go", "room"),
            ("23:05", "bedtime_mode", "on"),
            ("23:10", "sleep"),
            ("23:10", "alarms", _minutes(9.8)),
        ),
    ),
    Known(
        13140,
        "the 09:00 reset relights a room put dark during a 09:00 alarm's wake light",
        BEFORE_LATE_ALARM_FIX,
        "lights_put_out_by_hand_stay_out",
        day(
            f"{MONDAY} 08:30",
            1.5,
            ("08:30", "go", "room"),
            ("08:30", "sleep"),
            ("08:30", "alarms", 30.0),
            ("08:49", "wake"),
            ("08:50", "dial", "button_1_press_release"),
        ),
    ),
    Known(
        13120,
        "a tap on the Sleep button leaves the lights on",
        BEFORE_LATE_ALARM_FIX,
        "a_tap_on_sleep_puts_the_lights_out",
        day(
            f"{MONDAY} 22:00",
            1,
            ("22:00", "go", "room"),
            ("22:10", "dial", "button_2_press_release"),
        ),
    ),
    Known(
        13120,
        "a tap on the Sleep button early in the wake light does not stop it",
        BEFORE_LATE_ALARM_FIX,
        "a_tap_on_sleep_puts_the_lights_out",
        day(
            f"{MONDAY} 06:30",
            2,
            ("06:30", "go", "room"),
            ("06:30", "sleep"),
            ("06:30", "alarms", 30.0),
            ("07:01", "dial", "button_2_press_release"),
        ),
    ),
    Known(
        13120,
        "a tap on the Sleep button during a red alert flash leaves the lights on",
        BEFORE_LATE_ALARM_FIX,
        "a_tap_on_sleep_puts_the_lights_out",
        day(
            f"{MONDAY} 22:00",
            0.5,
            ("22:00", "go", "room"),
            ("22:09", "read", AIR + "carbon_dioxide", 1500),
            ("22:09:31", "dial", "button_2_press_release"),
        ),
    ),
    Known(
        13120,
        "a tap on the Sleep button as a bulb rejoins leaves the lights on",
        BEFORE_LATE_ALARM_FIX,
        "a_tap_on_sleep_puts_the_lights_out",
        day(
            f"{MONDAY} 22:00",
            0.5,
            ("22:00", "go", "room"),
            ("22:08", "fault", f"offline:{RIGHT}", 2.1),
            ("22:10", "dial", "button_2_press_release"),
        ),
    ),
    Known(
        13253,
        "an old off on the fan silences the white noise at night",
        BEFORE_OLD_OFF_FIX,
        "the_fan_hums_through_the_night",
        day(
            f"{MONDAY} 18:00",
            6,
            ("18:00", "go", "room"),
            ("18:05", "dial", "button_3_hold_release"),
            ("22:00", "dial", "button_2_press_release"),
        ),
    ),
)
