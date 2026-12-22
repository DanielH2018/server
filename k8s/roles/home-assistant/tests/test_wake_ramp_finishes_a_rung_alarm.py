"""A wake that has started ramps to full brightness, whatever the watch's next alarm says.

The watch moves next_alarm on within seconds of ringing, so sensor.bedroom_wake_start points at a
later alarm for most of the ramp. The next one may be days away, later the same morning, or inside
the ramp that is running.

The 05:00 fallback starts whatever bedroom_manual_off holds. A gate there made a night that ended with
manual-off on a night with no wake at all. Only the ramp honours it.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fake_home import FakeHome, automation

SATURDAY = datetime(2026, 12, 19, tzinfo=timezone.utc)
MONDAY = datetime(2026, 12, 14, tzinfo=timezone.utc)
WAKE_START = SATURDAY.replace(hour=6, minute=45)
ALARM_LEAD = 15
MANUAL_OFF = "input_boolean.bedroom_manual_off"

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
        assert home.calls[-1][1]["entity_id"] == "input_datetime.bedroom_wake_released"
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
