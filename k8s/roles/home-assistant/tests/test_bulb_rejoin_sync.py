"""bedroom_bulb_rejoin_sync puts one returning bulb in step with the bulbs that stayed reachable.

The action list runs for real against a fake room: `_run` interprets the step types the automation
uses and renders its templates with the macro harness, so a case states the room before the rejoin
and asserts the room after it.
"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja_harness import render_macro, render_template

FILES = Path(__file__).resolve().parent.parent / "files"
LIGHT = "lighting.jinja"
AL = "switch.bedroom_adaptive_lighting_bedroom"
BULB = "light.0x001788010ff4ac53"
LAMP = "light.0x001788010ff46108"
LEFT = "light.0x001788010ff47ed0"
REJOINED = 1_000_000.0

OFF = ("off", {})
UNAVAILABLE = ("unavailable", {})
WARM = ("on", {"brightness": 89, "color_mode": "color_temp", "color_temp_kelvin": 2770})
STALE = (
    "on",
    {"brightness": 255, "color_mode": "color_temp", "color_temp_kelvin": 4170},
)
NIGHTLIGHT = (
    "on",
    {"brightness": 8, "color_mode": "xy", "xy_color": (0.5614, 0.4156)},
)


def _light(entity_id: str, look: tuple, age: float = 600) -> SimpleNamespace:
    state, attributes = look
    return SimpleNamespace(
        entity_id=entity_id,
        state=state,
        attributes=dict(attributes),
        last_changed=REJOINED - age,
    )


class Room:
    """The three bulbs, Adaptive Lighting's manual lists, and a log of the calls made."""

    def __init__(self, bulb, lamp, left, peer_age: float = 600, manual=(LAMP, LEFT)):
        self.lights = {
            BULB: _light(BULB, bulb, age=0),
            LAMP: _light(LAMP, lamp, age=peer_age),
            LEFT: _light(LEFT, left, age=peer_age),
        }
        self.manual = {
            "manual_control_brightness": list(manual),
            "manual_control_color": list(manual),
        }
        self.calls: list[tuple[str, dict]] = []
        self.elapsed = 0
        self.failed_publishes = 0
        self.on_delay = lambda room: None
        self.on_bulb: dict[str, tuple] = {}

    def look(self, entity_id: str) -> tuple:
        light = self.lights[entity_id]
        return (light.state, light.attributes)

    def set(self, entity_id: str, look: tuple) -> None:
        light = self.lights[entity_id]
        light.state, light.attributes = look[0], dict(look[1])
        light.last_changed = REJOINED + self.elapsed

    def writes(self) -> list[tuple[str, dict]]:
        return [call for call in self.calls if call[0] != "mqtt.publish"]

    def light_calls(self) -> list[str]:
        return [name for name, _ in self.calls if name.startswith("light.")]

    def call(self, service: str, data: dict) -> None:
        self.calls.append((service, data))
        if service == "mqtt.publish":
            ieee = data["topic"].split("/")[1]
            peer = f"light.{ieee}"
            if peer in self.on_bulb:
                self.set(peer, self.on_bulb[peer])
            return
        if not service.startswith("light."):
            return
        assert data["entity_id"] == BULB, "only the bulb that rejoined is written"
        if self.failed_publishes:
            self.failed_publishes -= 1
        elif service == "light.turn_off":
            self.set(BULB, OFF)
        else:
            mode = "xy" if "xy_color" in data else "color_temp"
            shown = {
                k: v for k, v in data.items() if k not in ("entity_id", "transition")
            }
            self.set(BULB, ("on", {"color_mode": mode, **shown}))

    def context(self) -> dict:
        room = self

        class States:
            def __call__(self, entity_id):
                return "on" if entity_id == AL else room.lights[entity_id].state

            def __getitem__(self, entity_id):
                return room.lights[entity_id]

        def state_attr(entity_id, name):
            if entity_id == "light.bedroom_lights":
                return list(room.lights) if name == "entity_id" else None
            if entity_id == AL:
                return room.manual.get(name)
            return room.lights[entity_id].attributes.get(name)

        return {
            "trigger": SimpleNamespace(
                entity_id=BULB, to_state=SimpleNamespace(last_changed=REJOINED)
            ),
            "states": States(),
            "state_attr": state_attr,
            "is_state": lambda e, v: States()(e) == v,
            "is_state_attr": lambda e, n, v: state_attr(e, n) == v,
            "expand": lambda ids: [room.lights[i] for i in ids],
            "as_timestamp": lambda ts: ts,
        }


def _automation() -> dict:
    automations = yaml.safe_load((FILES / "automations" / "lighting.yaml").read_text())
    return next(a for a in automations if a["id"] == "bedroom_bulb_rejoin_sync")


def _render(value, scope: dict):
    """Render like HA does, which turns a rendered Python literal into its native type."""
    if isinstance(value, dict):
        return {k: _render(v, scope) for k, v in value.items()}
    if not isinstance(value, str):
        return value
    text = render_template(value, **scope)
    try:
        return ast.literal_eval(text)
    except ValueError, SyntaxError:
        return text


def _steps(steps: list, room: Room, scope: dict) -> bool:
    """Run the steps in order; False means a condition step stopped the run."""
    for step in steps:
        live = {**scope, **room.context()}
        if "variables" in step:
            for name, value in step["variables"].items():
                scope[name] = _render(value, {**scope, **room.context()})
        elif "condition" in step:
            if not _render(step["value_template"], live):
                return False
        elif "delay" in step:
            hours, minutes, seconds = map(int, step["delay"].split(":"))
            room.elapsed += hours * 3600 + minutes * 60 + seconds
            room.on_delay(room)
        elif "repeat" in step and "for_each" in step["repeat"]:
            for item in _render(step["repeat"]["for_each"], live):
                scope["repeat"] = SimpleNamespace(item=item)
                _steps(step["repeat"]["sequence"], room, scope)
        elif "repeat" in step:
            for index in range(1, 100):
                scope["repeat"] = SimpleNamespace(index=index)
                _steps(step["repeat"]["sequence"], room, scope)
                if _render(step["repeat"]["until"], {**scope, **room.context()}):
                    break
            else:
                pytest.fail("the retry loop has no bound")
        elif "if" in step:
            if _render(step["if"], live):
                _steps(step["then"], room, scope)
        elif "choose" in step:
            for branch in step["choose"]:
                if _render(branch["conditions"], live):
                    _steps(branch["sequence"], room, scope)
                    break
        elif "service" in step:
            data: dict = {**step.get("target", {}), **step.get("data", {})}
            rendered = {k: _render(v, live) for k, v in data.items()}
            room.call(step["service"], rendered)
        else:
            pytest.fail(f"step type the runner does not know: {step}")
    return True


def _run(room: Room) -> Room:
    _steps(_automation()["action"], room, {})
    return room


def test_every_group_member_triggers_on_a_return_including_one_after_a_restart():
    (trigger,) = _automation()["trigger"]
    config = (FILES / "configuration.yaml").read_text()
    assert set(trigger["entity_id"]) == {BULB, LAMP, LEFT}
    assert all(f"- {bulb}" in config for bulb in trigger["entity_id"])
    assert set(trigger["from"]) == {"unavailable", "unknown"}
    assert set(trigger["to"]) == {"on", "off"}


@pytest.mark.parametrize("peers", [WARM, NIGHTLIGHT])
@pytest.mark.parametrize("returned", [STALE, OFF])
def test_a_returning_bulb_copies_its_peers_within_a_minute(peers, returned):
    room = _run(Room(returned, peers, peers))
    assert room.look(BULB) == peers
    assert room.elapsed < 60


def test_peers_whose_ack_was_lost_are_read_back_before_the_copy():
    room = Room(WARM, OFF, OFF)
    room.on_bulb = {LAMP: WARM, LEFT: WARM}
    _run(room)
    assert room.look(BULB) == WARM
    assert "light.turn_off" not in room.light_calls()


def test_a_returning_bulb_goes_off_in_a_dark_room():
    room = _run(Room(STALE, OFF, OFF))
    assert room.look(BULB) == OFF
    assert room.light_calls() == ["light.turn_off"]


def test_one_reachable_peer_is_enough():
    assert _run(Room(STALE, WARM, UNAVAILABLE)).look(BULB) == WARM


def test_a_restart_that_returns_every_bulb_changes_nothing():
    room = _run(Room(STALE, WARM, WARM, peer_age=4.5))
    assert room.writes() == []


def test_no_reachable_peer_changes_nothing():
    assert _run(Room(STALE, UNAVAILABLE, UNAVAILABLE)).writes() == []


@pytest.mark.parametrize("other", [OFF, STALE, NIGHTLIGHT])
def test_peers_that_disagree_change_nothing(other):
    room = _run(Room(STALE, WARM, other))
    assert room.writes() == []
    assert room.elapsed < 60


def test_a_scene_landing_during_the_sync_wins():
    room = Room(STALE, WARM, WARM)

    def scene_lands(room):
        # One peer reports the scene before the other does.
        if room.elapsed >= 10 and room.look(LAMP) != NIGHTLIGHT:
            room.set(LAMP, NIGHTLIGHT)
        elif room.elapsed >= 15 and room.look(LEFT) != NIGHTLIGHT:
            room.set(LEFT, NIGHTLIGHT)

    room.on_delay = scene_lands
    assert _run(room).look(BULB) == NIGHTLIGHT
    assert room.elapsed < 60


def test_lights_out_before_the_first_write_keeps_the_room_dark():
    room = Room(STALE, WARM, WARM)

    def lights_out(room):
        if room.elapsed == 5:
            room.set(LAMP, OFF)
            room.set(LEFT, OFF)

    room.on_delay = lights_out
    assert _run(room).look(BULB) == OFF
    assert room.light_calls() == ["light.turn_off"]


def test_a_failed_publish_is_retried():
    room = Room(STALE, WARM, WARM)
    room.failed_publishes = 2
    assert _run(room).look(BULB) == WARM
    assert len(room.light_calls()) == 3


def test_a_bulb_that_drops_again_is_left_alone():
    room = Room(STALE, WARM, WARM)
    room.on_delay = lambda room: room.set(BULB, UNAVAILABLE)
    assert _run(room).writes() == []
    assert room.elapsed < 15


@pytest.mark.parametrize(("manual", "mode"), [((LAMP, LEFT), "true"), ((), "false")])
def test_the_bulb_gets_the_same_adaptive_lighting_owner_as_its_peers(manual, mode):
    room = _run(Room(STALE, WARM, WARM, manual=manual))
    assert room.calls[-1] == (
        "adaptive_lighting.set_manual_control",
        {"entity_id": AL, "lights": BULB, "manual_control": mode},
    )


def test_manual_control_mode_names_a_single_held_attribute():
    modes = {
        (b, c): render_macro(LIGHT, "manual_control_mode", b, c)
        for b in (True, False)
        for c in (True, False)
    }
    assert modes == {
        (True, True): "true",
        (True, False): "brightness",
        (False, True): "color",
        (False, False): "false",
    }


@pytest.mark.parametrize(("age", "settled"), [(29.9, "False"), (30, "True")])
def test_a_peer_is_settled_after_thirty_seconds(age, settled):
    assert render_macro(LIGHT, "peer_was_settled", REJOINED - age, REJOINED) == settled


@pytest.mark.parametrize(
    ("change", "in_step"),
    [
        ({"brightness": 94, "color_temp_kelvin": 2870}, "True"),
        ({"brightness": 95}, "False"),
        ({"color_temp_kelvin": 2871}, "False"),
        ({"brightness": None}, "False"),
    ],
)
def test_bulbs_in_step_allows_only_rounding(change, in_step):
    other = _light(LEFT, ("on", {**WARM[1], **change}))
    assert render_macro(LIGHT, "bulbs_in_step", _light(LAMP, WARM), other) == in_step


def test_a_peer_with_no_reported_color_is_not_copied():
    blank = _light(LAMP, ("on", {"brightness": None, "color_mode": None}))
    assert render_macro(LIGHT, "bulb_to_copy", [blank]) == ""
