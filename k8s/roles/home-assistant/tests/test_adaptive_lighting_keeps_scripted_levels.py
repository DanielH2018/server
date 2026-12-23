"""Adaptive Lighting leaves alone the brightness and color that a script or a scene sets.

With `adapt_only_on_bare_turn_on`, a turn-on that names only one of the two pauses Adaptive Lighting
for both, and the bulb keeps its last value for the other. So every script and scene names both.

The red alert flash names both too, so afterwards each bulb gets back the owner it had before:
Adaptive Lighting or a person.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from fake_home import AL, LAMP, LEFT, OFF, RIGHT, FakeHome, automation
from jinja_harness import render_template

FILES = Path(__file__).resolve().parent.parent / "files"
LIGHTS = "light.bedroom_lights"
COLORS = {"color_temp_kelvin", "rgb_color"}


def _configuration() -> dict:
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    return yaml.load((FILES / "configuration.yaml").read_text(), Loader=_Loader)


def _adaptive_lighting() -> dict:
    (bedroom,) = _configuration()["adaptive_lighting"]
    return bedroom


def _turn_ons(node) -> list[dict]:
    """The data of every light.turn_on of the bedroom group under `node`."""
    if isinstance(node, list):
        return [data for item in node for data in _turn_ons(item)]
    if not isinstance(node, dict):
        return []
    if node.get("service") == "light.turn_on":
        return [node["data"]] if node["target"]["entity_id"] == LIGHTS else []
    return [data for value in node.values() for data in _turn_ons(value)]


def _is_complete(data: dict, brightness_key: str) -> bool:
    return brightness_key in data and bool(COLORS & data.keys())


def test_a_scripted_turn_on_and_the_bedtime_fade_keep_their_levels():
    bedroom = _adaptive_lighting()
    assert bedroom["take_over_control"] is True
    assert bedroom["adapt_only_on_bare_turn_on"] is True
    assert bedroom["reset_manual_control_on_sleep_mode_change"] is False


def _group_members() -> list[str]:
    (group,) = _configuration()["light"]
    assert group["name"] == "Bedroom Lights"
    return group["entities"]


def test_adaptive_lighting_names_the_bulbs_of_the_group():
    """AL cannot expand an unavailable group, and forgets the pause of the bulbs it drops."""
    assert _adaptive_lighting()["lights"] == _group_members()


def test_the_pause_record_names_the_bulbs_of_the_group():
    persist = automation("lighting.yaml", "bedroom_al_pause_persist")
    (loaded,) = [step for step in persist["action"] if "if" in step]
    (bulbs,) = [
        step["variables"]["bulbs"]
        for step in loaded["then"]
        if "bulbs" in step.get("variables", {})
    ]
    assert bulbs == _group_members()


def test_every_scripted_turn_on_names_brightness_and_color():
    turn_ons = {}
    for path in sorted((FILES / "scripts").glob("*.yaml")):
        for name, script in yaml.safe_load(path.read_text()).items():
            turn_ons[name] = _turn_ons(script)
    assert turn_ons["bedroom_set_natural_brightness"] and turn_ons["bedroom_blip"]
    incomplete = {
        name: data
        for name, calls in turn_ons.items()
        for data in calls
        if not _is_complete(data, "brightness_pct")
    }
    assert not incomplete


def test_every_scene_names_brightness_and_color():
    """HA reproduces a scene's `brightness` (0-255) and drops `brightness_pct` without an error."""
    scenes = yaml.safe_load((FILES / "scenes.yaml").read_text())
    levels = {scene["id"]: scene["entities"][LIGHTS] for scene in scenes}
    assert "bedroom_nightlight" in levels
    incomplete = {
        name: light
        for name, light in levels.items()
        if not _is_complete(light, "brightness")
    }
    assert not incomplete


def test_a_scene_level_in_percent_is_flagged():
    light = {"state": "on", "rgb_color": [255, 140, 40], "brightness_pct": 3}
    assert not _is_complete(light, "brightness")


@pytest.mark.parametrize(
    ("manual_color", "expected"), [(["light.lamp"], True), ([], False), (None, False)]
)
def test_color_tracking_runs_only_while_adaptive_lighting_is_paused(
    manual_color, expected
):
    automations = yaml.safe_load((FILES / "automations" / "lighting.yaml").read_text())
    (track,) = [a for a in automations if a["id"] == "bedroom_color_track"]
    attributes = {
        ("switch.bedroom_adaptive_lighting_bedroom", "manual_control_color"): (
            manual_color
        ),
        (LIGHTS, "color_mode"): "color_temp",
        (LIGHTS, "color_temp_kelvin"): 2250,
    }
    templates = [
        c["value_template"]
        for c in track["condition"]
        if c["condition"] == "template" and "now()" not in c["value_template"]
    ]
    rendered = {
        render_template(
            template,
            is_state=lambda entity_id, state: False,
            states={"input_number.bedroom_light_expected_color_temp": "2200"}.get,
            state_attr=lambda entity_id, name: attributes[(entity_id, name)],
        )
        for template in templates
    }
    assert (rendered == {"True"}) is expected


SLEEP_SWITCH = "switch.adaptive_lighting_bedroom_adaptive_lighting_sleep_mode_bedroom"


@pytest.mark.parametrize("lit", [True, False])
def test_clearing_the_night_pauses_adaptive_lighting_before_its_sleep_switch(lit):
    """AL sends its daytime level to a bulb it owns the moment the switch goes off."""
    home = FakeHome(datetime(2027, 2, 8, 5, 25, tzinfo=timezone.utc))
    home.states[SLEEP_SWITCH] = "on"
    if lit:
        home.light(brightness=8)
    home.run_script("bedroom_clear_overrides")
    pause = (
        "adaptive_lighting.set_manual_control",
        {"entity_id": AL, "manual_control": True},
    )
    switch_off = ("switch.turn_off", {"entity_id": SLEEP_SWITCH})
    assert home.calls[1:] == ([pause, switch_off] if lit else [switch_off])


NOON = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
AXES = ("manual_control_brightness", "manual_control_color")


class FlashedRoom(FakeHome):
    """A lit room with Adaptive Lighting's two lists of bulbs that a person has set."""

    def __init__(self, brightness: list[str], color: list[str], switch: str = "on"):
        super().__init__(NOON)
        self.states[AL] = switch
        self.light(brightness_pct=45, color_temp_kelvin=3000)
        self._set_by_hand(brightness, color)

    def _set_by_hand(self, brightness: list[str], color: list[str]) -> None:
        for axis, bulbs in zip(AXES, (brightness, color), strict=True):
            self.attributes[(AL, axis)] = [b for b in self.bulbs if b in bulbs]

    def by_hand(self) -> tuple[list[str], list[str]]:
        brightness, color = (self.attributes[(AL, axis)] for axis in AXES)
        return brightness, color

    def light_command(self, name: str, data: dict, user_id: str | None = None) -> None:
        super().light_command(name, data, user_id)
        if name == "turn_on":
            self._set_by_hand(list(self.bulbs), list(self.bulbs))

    def call(self, service: str, data: dict) -> None:
        super().call(service, data)
        if service == "adaptive_lighting.set_manual_control":
            axes = {True: "bc", "true": "bc", "brightness": "b", "color": "c"}
            owned = axes.get(data["manual_control"], "")
            brightness, color = (
                {*bulbs} - {data["lights"]}
                | ({data["lights"]} if axis in owned else set())
                for axis, bulbs in zip("bc", self.by_hand(), strict=True)
            )
            self._set_by_hand([*brightness], [*color])


@pytest.mark.parametrize(
    ("brightness", "color"),
    [
        pytest.param([], [], id="Adaptive Lighting drives them"),
        pytest.param([RIGHT, LAMP, LEFT], [RIGHT, LAMP, LEFT], id="set by hand"),
        pytest.param([LAMP], [LAMP], id="one bulb set by hand"),
        pytest.param([], [LAMP], id="one bulb's color set by hand"),
    ],
)
def test_each_bulb_keeps_its_owner_through_the_red_alert_flash(brightness, color):
    room = FlashedRoom(brightness, color)
    room.run_script("bedroom_alert_pulse")
    assert "scene.turn_on" in [service for service, _ in room.calls]
    assert room.levels() == [45, 45, 45]
    assert room.by_hand() == (brightness, color)


def test_nothing_is_handed_to_an_adaptive_lighting_that_is_switched_off():
    room = FlashedRoom([], [], switch="off")
    room.run_script("bedroom_alert_pulse")
    assert "adaptive_lighting.set_manual_control" not in [s for s, _ in room.calls]


def test_a_bulb_that_went_off_is_left_alone():
    room = FlashedRoom([], [])
    room.on_sleep = lambda: room.bulbs.update({LEFT: OFF})
    room.run_script("bedroom_alert_pulse")
    given_back = [
        data["lights"]
        for service, data in room.calls
        if service == "adaptive_lighting.set_manual_control"
    ]
    assert given_back == [RIGHT, LAMP]
