"""Bedtime: the routine fades only lights that are already on, a sleeper gets no too-bright blip, and
the 20:00 prompt fires on every night that has no wind-down of its own still ahead.

The watch's Bedtime mode usually fires after the Tap Dial has turned the room off. An
unconditional `scene.turn_on` of `scene.bedroom_nightlight` turns the group ON, so the bedtime
routine relit a dark bedroom to amber 3% on most nights.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from fake_home import FakeHome, automation

SCRIPTS = (
    Path(__file__).resolve().parent.parent / "files" / "scripts" / "wake-and-sleep.yaml"
)


def _nightlight_steps(steps: list) -> list[tuple[str | None, dict]]:
    """Each nightlight `scene.turn_on` in `steps`, with the `if:` guarding it (None at top level)."""
    found = []
    for step in steps:
        if step.get("service") == "scene.turn_on":
            found.append((None, step))
        for nested in step.get("then", []):
            if nested.get("service") == "scene.turn_on":
                found.append((step.get("if"), nested))
    return [
        (guard, s)
        for guard, s in found
        if s.get("target", {}).get("entity_id") == "scene.bedroom_nightlight"
    ]


def test_the_nightlight_fade_is_gated_on_the_lights_being_on():
    sequence = yaml.safe_load(SCRIPTS.read_text())["bedroom_bedtime"]["sequence"]
    steps = _nightlight_steps(sequence)
    assert len(steps) == 1, steps
    guard, _ = steps[0]
    assert guard is not None, "the nightlight scene runs even when the room is dark"
    assert "is_state('light.bedroom_lights', 'on')" in guard, guard


def test_a_dark_room_does_not_pause_adaptive_lighting():
    """The pause outlives the sleep switch, so a bare turn-on would skip AL's sleep level."""
    sequence = yaml.safe_load(SCRIPTS.read_text())["bedroom_bedtime"]["sequence"]
    pause = "adaptive_lighting.set_manual_control"
    assert pause not in [step.get("service") for step in sequence]
    (fade,) = [step for step in sequence if "bedroom_nightlight" in str(step)]
    assert [step["service"] for step in fade["then"]] == [pause, "scene.turn_on"]


BLIP = automation("lighting.yaml", "bedroom_presence_blip")


@pytest.mark.parametrize(("sleep_mode", "blips"), [("on", False), ("off", True)])
def test_a_sleeper_who_stirs_in_a_bright_room_gets_no_blip(sleep_mode, blips):
    home = FakeHome(datetime(2027, 6, 9, 8, 10, tzinfo=timezone.utc))
    home.states["binary_sensor.bedroom_auto_light_allowed"] = "off"
    home.states["input_boolean.bedroom_sleep_mode"] = sleep_mode
    assert home.run_automation(BLIP) is blips


PROMPT = automation("wake-and-sleep.yaml", "bedroom_bedtime_prompt")
FRIDAY_20 = datetime(2026, 11, 13, 20, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("winddown", "prompted"),
    [
        pytest.param("unavailable", True, id="no alarm"),
        pytest.param("2026-11-13T18:30:00+00:00", True, id="wind-down passed"),
        pytest.param("2026-11-13T22:00:00+00:00", False, id="07:00 alarm tomorrow"),
        pytest.param("2026-11-14T00:30:00+00:00", False, id="09:30 alarm tomorrow"),
        pytest.param("2026-11-15T22:00:00+00:00", True, id="07:00 alarm on Monday"),
    ],
)
def test_the_fallback_prompts_unless_tonights_winddown_is_ahead(winddown, prompted):
    home = FakeHome(FRIDAY_20)
    home.states["sensor.bedroom_winddown_start"] = winddown
    assert home.run_automation(PROMPT, id="fallback") is prompted
