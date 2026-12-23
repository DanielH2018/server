"""Invariant: the 09:00 fallback reads the night's state before it clears it.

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
