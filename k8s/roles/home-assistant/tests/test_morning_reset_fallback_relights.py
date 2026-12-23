"""The fallback of the morning reset ends only a night that no wake ends, and reads that night first.

`bedroom_morning_reset` (files/automations/wake-and-sleep.yaml) fires on the real alarm and on a
09:00 fallback. The fallback hands the room back to automatic lighting when the night ran all the
way to 09:00 — without it the bedtime nightlight (RGB amber at 3%) holds the bedroom there for the
rest of the day, because colour tracking needs colour-temp mode, the presence branch is a noop
while the light is on, and only the wake-ramp release clears Adaptive Lighting's manual_control.

Its discriminator is `input_boolean.bedroom_sleep_mode`, Adaptive Lighting's sleep switch, or the
nightlight itself with no wake since. `script.bedroom_clear_overrides` turns the first two off. HA
evaluates a `variables:` step when it reaches it, so the capture has to sit BEFORE that call. Move it after and the branch still parses, still deploys, and can never fire again —
a regression with no error and no log line, visible only on a no-alarm morning. That ordering is
what this file pins.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fake_home import FakeHome
from jinja_harness import render_template

AUTOMATIONS = (
    Path(__file__).resolve().parent.parent
    / "files"
    / "automations"
    / "wake-and-sleep.yaml"
)

NINE = datetime(2026, 12, 19, 9, tzinfo=timezone.utc)
CLEAR = "script.bedroom_clear_overrides"
WRITER = "script.bedroom_lights_set"
SLEEP_MODE = "input_boolean.bedroom_sleep_mode"
AL_SLEEP = "switch.adaptive_lighting_bedroom_adaptive_lighting_sleep_mode_bedroom"
MANUAL_OFF = "input_boolean.bedroom_manual_off"
WAKE_START = "sensor.bedroom_wake_start"


def _morning_reset() -> dict:
    automations = yaml.safe_load(AUTOMATIONS.read_text())
    reset = [a for a in automations if a.get("id") == "bedroom_morning_reset"]
    assert reset, "bedroom_morning_reset is gone from %s" % AUTOMATIONS.name
    return reset[0]


def _fallback_branch() -> dict:
    branches = [
        step
        for step in _morning_reset()["action"]
        if isinstance(step, dict) and "fallback" in str(step.get("if", ""))
    ]
    assert len(branches) == 1, branches
    return branches[0]


def test_the_night_state_is_captured_before_the_overrides_are_cleared():
    actions = _morning_reset()["action"]
    captures = [i for i, step in enumerate(actions) if "variables" in step]
    clears = [i for i, step in enumerate(actions) if step.get("service") == CLEAR]
    assert captures and clears, actions
    assert captures[0] < clears[0], (
        "the variables step must precede %s, which turns bedroom_sleep_mode off" % CLEAR
    )
    captured = actions[captures[0]]["variables"]
    assert SLEEP_MODE in captured["was_sleeping"], captured
    assert "light.bedroom_lights" in captured["light_on"], captured


def test_the_fallback_branch_relights_through_the_sanctioned_writer():
    branch = _fallback_branch()
    condition = branch["if"]
    assert "was_sleeping" in condition and "light_on" in condition, condition
    assert branch["then"] == [{"service": WRITER, "data": {"reason": "natural"}}], (
        branch["then"]
    )


@pytest.mark.parametrize(
    ("on", "expected"),
    [
        ({SLEEP_MODE, AL_SLEEP}, "True"),
        ({AL_SLEEP}, "True"),  # after a Tap Dial button-4 tap
        (set(), "False"),
    ],
)
def test_either_sleep_flag_counts_as_a_night(on, expected):
    (captured,) = [
        s["variables"] for s in _morning_reset()["action"] if "variables" in s
    ]
    rendered = render_template(
        captured["was_sleeping"],
        is_state=lambda entity_id, state: (entity_id in on) == (state == "on"),
        state_attr=lambda entity_id, name: None,
        now=lambda: NINE,
    )
    assert rendered == expected


NIGHTLIGHT = {"color_mode": "xy", "brightness": 8}


@pytest.mark.parametrize(
    ("light", "last_wake_h", "level"),
    [
        pytest.param(NIGHTLIGHT, 24, 45, id="left on since an arrival before 05:00"),
        pytest.param(NIGHTLIGHT, 3, 3, id="chosen after today's wake"),
        pytest.param(
            {"color_mode": "color_temp", "brightness": 10}, 24, 4, id="dimmed by hand"
        ),
        pytest.param({"color_mode": "xy", "brightness": 128}, 24, 50, id="a color"),
    ],
)
def test_nine_o_clock_ends_only_a_nightlight_left_from_the_night(
    light, last_wake_h, level
):
    home = FakeHome(NINE)
    home.light(**light)
    home.stamp("input_datetime.bedroom_last_wake", NINE - timedelta(hours=last_wake_h))
    home.run_automation(_morning_reset(), id="fallback")
    shown = home.context()["state_attr"]("light.bedroom_lights", "brightness")
    assert round(shown / 2.55) == level


def _night(now: datetime, wake_start: datetime | None) -> FakeHome:
    """A night still running, with the last wake a day ago."""
    home = FakeHome(now)
    home.states |= {SLEEP_MODE: "on", MANUAL_OFF: "on"}
    home.states[WAKE_START] = wake_start.isoformat() if wake_start else "unavailable"
    home.stamp("input_datetime.bedroom_last_wake", now - timedelta(days=1))
    return home


def _night_ended(home: FakeHome) -> bool:
    flags = {home.states[SLEEP_MODE], home.states[MANUAL_OFF]}
    assert len(flags) == 1, "the reset clears both or neither"
    return flags == {"off"}


def test_nine_o_clock_ends_a_night_with_no_alarm():
    home = _night(NINE, wake_start=None)
    home.run_automation(_morning_reset(), id="fallback", platform="time")
    assert _night_ended(home)


@pytest.mark.parametrize("ahead_min", [45, 0, -0.005])
def test_nine_o_clock_leaves_a_night_whose_alarm_is_near(ahead_min):
    """A time trigger runs a fraction of a second late, so a wake due at 09:00 is just past."""
    home = _night(NINE, NINE + timedelta(minutes=ahead_min))
    home.run_automation(_morning_reset(), id="fallback", platform="time")
    assert not _night_ended(home)


def test_nine_o_clock_leaves_an_off_pressed_during_the_wake_light():
    home = _night(NINE, wake_start=None)
    home.stamp("input_datetime.bedroom_last_wake", NINE - timedelta(minutes=15))
    home.run_automation(_morning_reset(), id="fallback", platform="time")
    assert not _night_ended(home)


@pytest.mark.parametrize(
    ("at", "was", "now", "ends"),
    [
        pytest.param("09:10", "09:45", None, True, id="cancelled"),
        pytest.param("09:10", "09:45", "10:15", False, id="moved to later"),
        pytest.param("08:30", "09:45", None, False, id="09:00 is still to come"),
        pytest.param("10:00", "09:45", None, False, id="the watch moved on"),
        pytest.param("09:10", None, "10:15", False, id="an alarm is set"),
        pytest.param("09:10", None, None, False, id="no alarm before or after"),
    ],
)
def test_a_late_alarm_cancelled_after_nine_ends_the_night(at, was, now, ends):
    def moment(clock: str) -> datetime:
        hour, minute = map(int, clock.split(":"))
        return NINE.replace(hour=hour, minute=minute)

    home = _night(moment(at), moment(now) if now else None)
    if at == "10:00":
        home.stamp("input_datetime.bedroom_last_wake", moment("09:45"))
    old = SimpleNamespace(state=moment(was).isoformat() if was else "unavailable")
    trigger = {"id": "fallback", "platform": "state", "from_state": old}
    home.run_automation(_morning_reset(), **trigger)
    assert _night_ended(home) is ends


def test_an_alarm_edited_in_the_evening_does_not_end_the_night():
    evening = NINE.replace(hour=22)
    home = _night(evening, None)
    old = SimpleNamespace(state=(evening + timedelta(hours=9)).isoformat())
    trigger = {"id": "fallback", "platform": "state", "from_state": old}
    home.run_automation(_morning_reset(), **trigger)
    assert not _night_ended(home)


def test_the_cancelled_alarm_reaches_the_fallback():
    triggers = [
        t for t in _morning_reset()["trigger"] if t.get("entity_id") == WAKE_START
    ]
    assert triggers == [
        {"platform": "state", "entity_id": WAKE_START, "id": "fallback"}
    ]
