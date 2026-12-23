"""A wake that has started ramps to full brightness, whatever the watch's next alarm says.

The watch moves next_alarm on within seconds of ringing, so sensor.bedroom_wake_start points at a
later alarm for most of the ramp. The next one may be days away, later the same morning, or inside
the ramp that is running.

The 05:00 fallback starts whatever bedroom_manual_off holds. A gate there made a night that ended with
manual-off on a night with no wake at all. Only the ramp honours it.

A level set by hand wins over the ramp: a dimmer one stops it for that morning, and a brighter one
holds until the ramp passes it. A tap on the Sleep button stops it at any point.
"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fake_home import GROUP, LAMP, LEFT, RIGHT, FakeHome, automation

SATURDAY = datetime(2026, 12, 19, tzinfo=timezone.utc)
MONDAY = datetime(2026, 12, 14, tzinfo=timezone.utc)
WAKE_START = SATURDAY.replace(hour=6, minute=45)
ALARM_LEAD = 15
MANUAL_OFF = "input_boolean.bedroom_manual_off"
PRESENCE = "binary_sensor.aqara_fp300_presence"
SAVE = "homeassistant.save_persistent_states"

RESET, RAMP, FALLBACK = (
    automation("wake-and-sleep.yaml", automation_id)
    for automation_id in (
        "bedroom_morning_reset",
        "bedroom_wake_ramp",
        "bedroom_fallback_wake",
    )
)


def _tick(home: FakeHome) -> bool:
    """Run one minute of the wake automations; True means it released the room to AL."""
    home.calls.clear()
    if home.states["sensor.bedroom_wake_start"] == home.now.isoformat():
        home.run_automation(RESET, id="alarm")
    home.run_automation(RAMP)
    home.run_automation(FALLBACK)
    released = "adaptive_lighting.apply" in [service for service, _ in home.calls]
    if released:
        assert "input_datetime.bedroom_wake_released" in [
            data.get("entity_id") for _, data in home.calls
        ]
    return released


def _wake(
    minutes: int, next_alarm_min: float | None = None, moved_at: int = ALARM_LEAD + 1
) -> tuple[FakeHome, dict[int, int], list[int]]:
    """Run an alarm's wake; the watch moves on to an alarm `next_alarm_min` after the first.

    Returns the home, the Lamp's level at each minute, and the minutes that released the room.
    """
    home = FakeHome(WAKE_START)
    home.states["sensor.bedroom_wake_start"] = WAKE_START.isoformat()
    levels, releases = {}, []
    for minute in range(minutes):
        home.now = WAKE_START + timedelta(minutes=minute)
        if minute == moved_at:
            home.states["sensor.bedroom_wake_start"] = (
                (WAKE_START + timedelta(minutes=next_alarm_min)).isoformat()
                if next_alarm_min
                else "unavailable"
            )
        if _tick(home):
            releases.append(minute)
        levels[minute] = home.levels()[0]
    return home, levels, releases


def test_a_saturday_alarm_ramps_on_and_releases_after_the_watch_moves_on():
    _, levels, releases = _wake(91, next_alarm_min=2 * 24 * 60)
    ramp = [levels[minute] for minute in range(45)]
    assert ramp == sorted(ramp)
    assert ramp[0] == 1 and ramp[16] < 5 and ramp[-1] > 90, ramp
    assert releases == [45], "a second release would take back a level set by hand"


def test_a_release_is_saved_because_a_kill_would_bring_the_old_stamp_back():
    home, _, releases = _wake(46)
    assert releases == [45]
    assert home.calls[-1][0] == SAVE


@pytest.fixture(scope="module")
def one_alarm() -> dict[int, int]:
    _, levels, _ = _wake(60)
    return levels


@pytest.mark.parametrize("moved_at", [5, ALARM_LEAD + 1])
@pytest.mark.parametrize("next_alarm_min", [20, 44, 60])
def test_a_later_alarm_the_same_morning_does_not_pause_the_ramp(
    one_alarm, next_alarm_min, moved_at
):
    _, two_alarms, releases = _wake(60, next_alarm_min, moved_at)
    assert two_alarms == one_alarm
    assert releases == [45]


def test_an_alarm_after_the_ramp_starts_its_own():
    _, levels, releases = _wake(130, next_alarm_min=60)
    assert [levels[60], levels[104]] == [levels[0], levels[44]]
    assert releases == [45, 105]


def test_an_alarm_inside_the_ramp_still_clears_a_manual_off(one_alarm):
    home, _, _ = _wake(30, next_alarm_min=30)
    home.call("light.turn_off", {"entity_id": "light.bedroom_lights"})
    home.states[MANUAL_OFF] = "on"
    home.now = WAKE_START + timedelta(minutes=29)
    _tick(home)
    assert home.lit() == []
    home.now = WAKE_START + timedelta(minutes=30)
    _tick(home)
    assert home.levels()[0] == one_alarm[30]


@pytest.mark.parametrize("missed", ["restarting", "not_home"])
@pytest.mark.parametrize("next_alarm_min", [60, 2 * 24 * 60])
def test_a_wake_whose_first_minutes_were_missed_still_finishes(
    one_alarm, next_alarm_min, missed
):
    home = FakeHome(WAKE_START)
    home.states["sensor.bedroom_wake_start"] = WAKE_START.isoformat()
    home.stamp("input_datetime.bedroom_last_wake", WAKE_START - timedelta(days=1))
    overnight = (MANUAL_OFF, "input_boolean.bedroom_sleep_mode")
    home.states.update(dict.fromkeys(overnight, "on"))
    levels, releases = {}, []
    for minute in range(50):
        home.now = WAKE_START + timedelta(minutes=minute)
        home.states["person.daniel"] = (
            "not_home" if missed == "not_home" and minute < 2 else "home"
        )
        if minute == ALARM_LEAD + 1:
            next_alarm = WAKE_START + timedelta(minutes=next_alarm_min)
            home.states["sensor.bedroom_wake_start"] = next_alarm.isoformat()
        if minute < 2 and missed == "restarting":
            continue
        if _tick(home):
            releases.append(minute)
        levels[minute] = home.levels()[0]
    assert all(levels[minute] == one_alarm[minute] for minute in range(2, 45))
    assert [home.states[flag] for flag in overnight] == ["off", "off"]
    assert releases == [45]


SHUT_GATES = pytest.mark.parametrize(
    ("entity_id", "shut", "open_"),
    [
        (MANUAL_OFF, "on", "off"),
        ("person.daniel", "not_home", "home"),
    ],
)


@SHUT_GATES
def test_a_lit_room_waits_for_its_gate(entity_id, shut, open_):
    home, _, _ = _wake(45)
    home.now = WAKE_START + timedelta(minutes=45)
    home.states[entity_id] = shut
    assert not _tick(home)
    home.states[entity_id] = open_
    assert _tick(home)


@SHUT_GATES
def test_lights_off_at_the_ramp_end_keep_their_next_level(entity_id, shut, open_):
    """The dark room is stamped at minute 45, so the turn-on at minute 60 is not taken back."""
    home, _, _ = _wake(30)
    home.call("light.turn_off", {"entity_id": "light.bedroom_lights"})
    home.states[entity_id] = shut
    releases = []
    for minute in range(30, 91):
        if minute == 60:
            home.states[entity_id] = open_
            home.light(brightness_pct=40)
        home.now = WAKE_START + timedelta(minutes=minute)
        if _tick(home):
            releases.append(minute)
    assert releases == [45]


def _fallback_starts(home: FakeHome) -> bool:
    _tick(home)
    return home.states["input_datetime.bedroom_last_wake"] == home.now.strftime(
        "%Y-%m-%d %H:%M:%S"
    )


@pytest.mark.parametrize("weekday", range(7))
def test_a_wake_with_no_alarm_starts_on_weekdays_only(weekday):
    home = FakeHome(MONDAY + timedelta(days=weekday, hours=5))
    home.stamp("input_datetime.bedroom_last_wake", home.now - timedelta(days=1))
    assert _fallback_starts(home) is (weekday < 5)


def test_the_fallback_defers_to_an_alarm_later_today():
    home = FakeHome(MONDAY + timedelta(hours=5))
    alarm = home.now + timedelta(hours=3)
    home.states["sensor.bedroom_wake_start"] = alarm.isoformat()
    assert not _fallback_starts(home)


def test_a_fallback_wake_ramps_to_full_and_releases():
    start = MONDAY + timedelta(hours=5)
    home = FakeHome(start)
    levels, releases = [], []
    for minute in range(91):
        home.now = start + timedelta(minutes=minute)
        if _tick(home):
            releases.append(minute)
        levels.append(home.levels()[0])
    assert levels[:45] == sorted(levels[:45])
    assert levels[0] == 1 and levels[44] > 90
    assert releases == [45]


def _fallback_started_with_manual_off_on() -> FakeHome:
    home = FakeHome(MONDAY + timedelta(hours=5, minutes=10))
    home.states[MANUAL_OFF] = "on"
    assert home.run_automation(FALLBACK)
    return home


def test_the_fallback_starts_with_manual_off_on_and_clears_it():
    home = _fallback_started_with_manual_off_on()
    assert home.states[MANUAL_OFF] == "off"
    assert home.levels() == [1, 1, 1]


def test_a_fallback_ramp_stops_on_manual_off():
    home = _fallback_started_with_manual_off_on()
    home.now += timedelta(minutes=30)
    home.states[MANUAL_OFF] = "on"
    home.run_automation(RAMP)
    assert home.levels() == [1, 1, 1]
    home.states[MANUAL_OFF] = "off"
    home.run_automation(RAMP)
    assert min(home.levels()) > 10


TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")


def _by_voice(home: FakeHome, **level: object) -> None:
    """Ask for a level with a user in the context; the detector hears it before the lights change."""
    detect = automation("lighting.yaml", "bedroom_wake_hand_level_detect")
    home.on_light_command = lambda event: home.run_automation(detect, event=event)
    home.light_command("turn_on", {"entity_id": GROUP, **level}, user_id="daniel")
    home.on_light_command = lambda event: None


def _press(home: FakeHome, action: str) -> None:
    assert home.run_automation(TAP_DIAL, payload_json=SimpleNamespace(action=action))


def _dial_down(home: FakeHome) -> None:
    home.states["timer.bedroom_light_dial"] = "active"
    _press(home, "dial_rotate_left_step")


def _shown(home: FakeHome) -> int:
    return round((home.context()["state_attr"](GROUP, "brightness") or 0) / 2.55)


def _go_on(home: FakeHome, minutes: range, start: datetime = WAKE_START) -> list[int]:
    """Run more minutes of the wake that began at `start`; returns the level after each."""
    levels = []
    for minute in minutes:
        home.now = start + timedelta(minutes=minute)
        _tick(home)
        levels.append(_shown(home))
    return levels


def _dimmed_mid_ramp(dim: Callable[[FakeHome], None]) -> FakeHome:
    home, levels, _ = _wake(37)
    assert levels[36] == 28
    home.now += timedelta(seconds=20)
    home.calls.clear()
    dim(home)
    assert SAVE in [service for service, _ in home.calls]
    return home


@pytest.mark.parametrize(
    ("dim", "level"),
    [
        pytest.param(lambda home: _by_voice(home, brightness_pct=8), 8, id="voice"),
        pytest.param(lambda home: _by_voice(home, brightness=8), 3, id="scene"),
        pytest.param(
            lambda home: _by_voice(home, brightness_step_pct=-10), 18, id="voice step"
        ),
        pytest.param(_dial_down, 16, id="dial"),
        pytest.param(lambda home: _press(home, "button_2_hold_release"), 3, id="B2"),
        pytest.param(
            lambda home: _press(home, "button_2_press_release"), 0, id="bedtime"
        ),
    ],
)
def test_a_dimmer_level_stops_the_wake_light_for_that_morning_only(dim, level):
    home = _dimmed_mid_ramp(dim)
    assert _go_on(home, range(37, 95)) == [level] * 58, "nor may the release take it"
    tomorrow = WAKE_START + timedelta(days=1)
    home.states["sensor.bedroom_wake_start"] = tomorrow.isoformat()
    levels = _go_on(home, range(45), tomorrow)
    assert levels[0] == 1 and levels[-1] > 90


@pytest.mark.parametrize("minute", [0, 1, 16, 44])
def test_a_tap_on_sleep_stops_the_wake_light_at_any_point_of_the_ramp(minute):
    home, _, _ = _wake(minute + 1)
    home.now += timedelta(seconds=20)
    _press(home, "button_2_press_release")
    after = range(minute + 1, 95)
    assert _go_on(home, after) == [0] * len(after)
    assert home.states[MANUAL_OFF] == "off"
    tomorrow = WAKE_START + timedelta(days=1)
    home.states["sensor.bedroom_wake_start"] = tomorrow.isoformat()
    levels = _go_on(home, range(45), tomorrow)
    assert levels[0] == 1 and levels[-1] > 90


def test_a_dim_whose_reply_is_lost_still_stops_the_wake_light():
    home, _, _ = _wake(37)
    home.lost_replies = dict.fromkeys((RIGHT, LAMP, LEFT), 1)
    _by_voice(home, brightness_pct=8)
    home.calls.clear()
    _go_on(home, range(37, 50))
    assert "light.turn_on" not in [service for service, _ in home.calls]


def test_lights_dialled_to_nothing_stay_off():
    home, _, _ = _wake(31)
    _dial_down(home)
    _dial_down(home)
    assert home.states[MANUAL_OFF] == "on"
    assert _go_on(home, range(31, 95)) == [0] * 64


def test_a_brighter_level_holds_until_the_ramp_passes_it(one_alarm):
    home, _, _ = _wake(21)
    home.now += timedelta(seconds=30)
    _by_voice(home, brightness_pct=60)
    levels = _go_on(home, range(21, 45))
    assert levels == [max(60, one_alarm[minute]) for minute in range(21, 45)]


def test_a_tick_before_the_bulbs_answer_does_not_undo_a_brighter_level():
    home, _, _ = _wake(21)
    home.now = WAKE_START + timedelta(minutes=21)
    home.lost_replies = dict.fromkeys((RIGHT, LAMP, LEFT), 1)
    _by_voice(home, brightness_pct=60)
    home.now += timedelta(seconds=1)
    home.calls.clear()
    _tick(home)
    assert "light.turn_on" not in [service for service, _ in home.calls]


def test_a_lost_reply_does_not_stop_the_ramp(one_alarm):
    home = FakeHome(WAKE_START)
    home.states["sensor.bedroom_wake_start"] = WAKE_START.isoformat()
    home.light(brightness_pct=35)
    home.lost_replies = dict.fromkeys((RIGHT, LAMP, LEFT), 2)
    levels = _go_on(home, range(45))
    assert levels[0] == 35, "the lights obeyed, and HA never heard so"
    assert levels[1:] == [one_alarm[minute] for minute in range(1, 45)]


def test_button_1_resumes_a_stopped_wake_light(one_alarm):
    home = _dimmed_mid_ramp(lambda home: _by_voice(home, brightness_pct=8))
    _press(home, "button_1_hold_release")
    assert one_alarm[36] <= _shown(home) <= one_alarm[37]
    assert _go_on(home, range(37, 45)) == [one_alarm[m] for m in range(37, 45)]


def test_an_alarm_inside_the_ramp_leaves_a_dimmed_light_alone():
    home, _, _ = _wake(37, next_alarm_min=40)
    _by_voice(home, brightness_pct=8)
    assert _go_on(home, range(37, 50)) == [8] * 13


@pytest.mark.parametrize(
    ("empty_from", "off_at"),
    [
        pytest.param(25, 75, id="left during the ramp"),
        pytest.param(73, 78, id="a restart at minute 73 starts the FP300 over"),
        pytest.param(None, None, id="still in the room"),
    ],
)
def test_a_room_left_during_the_ramp_goes_dark_half_an_hour_after_it(
    empty_from, off_at
):
    home, _, _ = _wake(25)
    if empty_from:
        home.states[PRESENCE] = "off"
        home.changed[PRESENCE] = WAKE_START + timedelta(minutes=empty_from)
    levels = _go_on(home, range(25, 95))
    dark = [minute for minute, level in enumerate(levels, 25) if not level]
    assert dark == ([] if off_at is None else list(range(off_at, 95)))


@pytest.mark.parametrize(
    "asked_at",
    [
        pytest.param(74.5, id="just before the lights would go off"),
        pytest.param(80.5, id="after they went off"),
    ],
)
def test_lights_asked_for_by_a_person_the_fp300_does_not_see_stay_on(
    asked_at,
):
    home, _, _ = _wake(25)
    home.states[PRESENCE] = "off"
    home.changed[PRESENCE] = WAKE_START + timedelta(minutes=25)
    _go_on(home, range(25, int(asked_at) + 1))
    home.call("light.turn_off", {"entity_id": GROUP})
    home.now = WAKE_START + timedelta(minutes=asked_at)
    _by_voice(home, brightness_pct=40)
    after = range(int(asked_at) + 1, 95)
    assert _go_on(home, after) == [40] * len(after)
