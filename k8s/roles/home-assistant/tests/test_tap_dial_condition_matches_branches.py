"""bedroom_tap_dial_control admits exactly the actions a branch handles (#8387).

An action no branch handles still takes one of the automation's 10 queue slots, so a dial burst's
brightness_step_* and non-release button events pushed real dial steps out of the queue.
"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from jinja_harness import render_template

LIGHTING = (
    Path(__file__).resolve().parent.parent / "files" / "automations" / "lighting.yaml"
)


def _tap_dial() -> dict:
    automations = yaml.safe_load(LIGHTING.read_text())
    return next(a for a in automations if a.get("id") == "bedroom_tap_dial_control")


def _branch_actions() -> list[str]:
    branches = _tap_dial()["action"][1]["choose"]
    found = []
    for branch in branches:
        found += re.findall(r"act == '([a-z0-9_]+)'", branch["conditions"])
    return found


def _admits(payload) -> bool:
    template = _tap_dial()["condition"][0]["value_template"]
    trigger = {} if payload is None else {"payload_json": payload}
    return render_template(template, trigger=trigger) == "True"


def test_every_button_branch_action_is_admitted():
    actions = _branch_actions()
    assert "button_4_hold_release" in actions
    for action in actions:
        assert _admits({"action": action}), action


def test_dial_rotations_are_admitted():
    assert _admits({"action": "dial_rotate_right_step"})


@pytest.mark.parametrize(
    "payload",
    [
        {"action": "brightness_step_up"},
        {"action": "brightness_step_down"},
        {"action": "button_1_press"},
        {"action": "button_3_hold"},
        {"action": ""},
        {"battery": 80},
        None,
    ],
)
def test_unhandled_payloads_are_dropped(payload):
    assert not _admits(payload)


def _button_branches() -> dict[str, list]:
    return {
        action: b["sequence"]
        for b in _tap_dial()["action"][1]["choose"]
        for action in re.findall(r"act == '([a-z0-9_]+)'", b["conditions"])
    }


def _dial_choice() -> dict:
    dial = next(
        b
        for b in _tap_dial()["action"][1]["choose"]
        if "act.startswith('dial_rotate_')" in b["conditions"]
    )
    return next(step for step in dial["sequence"] if "if" in step)


def test_dial_drives_the_fan_unless_the_light_window_is_open():
    choice = _dial_choice()
    assert "timer.bedroom_light_dial" in choice["if"]
    assert "light.bedroom_lights" in str(choice["then"])
    assert "bedroom_fan_nudge" not in str(choice["then"])
    assert "bedroom_fan_nudge" in str(choice["else"])
    assert "light.bedroom_lights" not in str(choice["else"])


def test_fan_dial_starts_the_nudge_without_waiting():
    nudge = _dial_choice()["else"][-1]
    assert nudge["service"] == "script.turn_on"
    assert nudge["target"]["entity_id"] == "script.bedroom_fan_nudge"


def _light_step() -> dict:
    (light_step, restart_window) = _dial_choice()["then"]
    assert restart_window["service"] == "timer.start"
    return light_step


def _lights_naturally(step: int, lights: str) -> bool:
    return (
        render_template(
            _light_step()["if"],
            step=step,
            is_state=lambda entity, state: (
                entity == "light.bedroom_lights" and state == lights
            ),
        )
        == "True"
    )


@pytest.mark.parametrize(
    ("step", "lights", "natural"),
    [(1, "off", True), (1, "on", False), (-1, "off", False), (-1, "on", False)],
)
def test_light_dial_lights_from_off_only_on_a_right_turn(step, lights, natural):
    assert _lights_naturally(step, lights) is natural


def test_light_dial_from_off_goes_through_the_tracker_arming_script():
    (natural,) = _light_step()["then"]
    assert natural["service"] == "script.bedroom_set_natural_brightness"
    assert natural["data"]["brightness_pct"] == "{{ light_step_pct }}"
    (step,) = _light_step()["else"]
    assert step["data"]["brightness_step_pct"] == "{{ light_step_pct * step }}"


def _seeds(nudge_state: str, last_triggered, now: datetime) -> bool:
    template = _dial_choice()["else"][0]["if"]
    return (
        render_template(
            template,
            is_state=lambda entity, state: (
                entity == "script.bedroom_fan_nudge" and state == nudge_state
            ),
            state_attr=lambda entity, attr: last_triggered,
            now=lambda: now,
        )
        == "True"
    )


@pytest.mark.parametrize(
    ("nudge_state", "seconds_since_last", "seeds"),
    [
        ("off", None, True),
        ("off", 31, True),
        ("off", 10, False),
        ("on", 120, False),
    ],
)
def test_fan_accumulator_reseeds_only_after_a_quiet_spell(
    nudge_state, seconds_since_last, seeds
):
    now = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
    last = (
        None
        if seconds_since_last is None
        else now - timedelta(seconds=seconds_since_last)
    )
    assert _seeds(nudge_state, last, now) is seeds


def test_button_2_press_runs_bedtime_and_hold_toggles_sleep():
    branches = _button_branches()
    assert branches["button_2_press_release"] == [{"service": "script.bedroom_bedtime"}]
    assert "scene.bedroom_nightlight" in str(branches["button_2_hold_release"])


def test_button_4_hold_toggles_the_light_dial_window():
    (toggle,) = _button_branches()["button_4_hold_release"]
    assert "timer.bedroom_light_dial" in toggle["if"]
    for branch, service in (("then", "timer.cancel"), ("else", "timer.start")):
        (step,) = toggle[branch]
        assert step["service"] == service
        assert step["target"]["entity_id"] == "timer.bedroom_light_dial"


def test_fan_setting_buttons_stop_queued_nudges_first():
    branches = _button_branches()
    for action in (
        "button_1_hold_release",
        "button_3_hold_release",
        "button_4_press_release",
    ):
        first = branches[action][0]
        assert first["service"] == "script.turn_off", action
        assert first["target"]["entity_id"] == "script.bedroom_fan_nudge", action
