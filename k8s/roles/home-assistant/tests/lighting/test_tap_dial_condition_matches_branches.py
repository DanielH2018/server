"""bedroom_tap_dial_control admits exactly the actions a branch handles (#8387).

An action no branch handles still takes one of the automation's 10 queue slots, so a dial burst's
brightness_step_* and non-release button events pushed real dial steps out of the queue.
"""

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fake_home import AL, FakeHome, automation
from jinja_harness import render_template

TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")


def _branch_actions() -> list[str]:
    branches = TAP_DIAL["action"][1]["choose"]
    found = []
    for branch in branches:
        found += re.findall(r"act == '([a-z0-9_]+)'", branch["conditions"])
    return found


def _admits(payload) -> bool:
    template = TAP_DIAL["condition"][0]["value_template"]
    trigger = {} if payload is None else {"payload_json": payload}
    return render_template(template, trigger=trigger) == "True"


def test_every_action_a_branch_handles_is_admitted():
    actions = _branch_actions()
    assert "button_4_hold_release" in actions
    for action in [*actions, "dial_rotate_right_step", "dial_rotate_left_step"]:
        assert _admits({"action": action}), action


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
        for b in TAP_DIAL["action"][1]["choose"]
        for action in re.findall(r"act == '([a-z0-9_]+)'", b["conditions"])
    }


def _dial_choice() -> dict:
    dial = next(
        b
        for b in TAP_DIAL["action"][1]["choose"]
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


@pytest.mark.parametrize(
    ("turn", "lit", "level", "tracked"),
    [
        pytest.param("right", False, 12, "2900", id="right lights a dark room"),
        pytest.param("left", False, None, "2700", id="left leaves it dark"),
        pytest.param("right", True, 52, "2700", id="right brightens"),
        pytest.param("left", True, 28, "2700", id="left dims"),
    ],
)
def test_light_dial_lights_a_dark_room_in_the_tracked_color(turn, lit, level, tracked):
    home = FakeHome(datetime(2026, 12, 5, 22, tzinfo=timezone.utc))
    home.states["timer.bedroom_light_dial"] = "active"
    home.attributes[(AL, "color_temp_kelvin")] = 2900
    if lit:
        home.light(brightness_pct=40)
    payload = SimpleNamespace(action=f"dial_rotate_{turn}_step")
    assert home.run_automation(TAP_DIAL, payload_json=payload)
    assert home.levels() == [level] * 3
    tracker = "input_number.bedroom_light_expected_color_temp"
    assert home.states[tracker] == tracked
    assert home.calls[-1][0] == "timer.start"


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
