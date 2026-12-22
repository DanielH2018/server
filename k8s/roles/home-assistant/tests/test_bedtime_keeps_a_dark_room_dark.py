"""Invariant: `script.bedroom_bedtime` fades only lights that are already on.

The watch's Bedtime mode usually fires after the Tap Dial has turned the room off. An
unconditional `scene.turn_on` of `scene.bedroom_nightlight` turns the group ON, so the bedtime
routine relit a dark bedroom to amber 3% on most nights.
"""

from pathlib import Path

import yaml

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
