"""A bulb that missed the group's "off" gets it again, and a stale `on` leaves no arrival in the dark.

No bulb answers a group command, and Zigbee2MQTT shows all three off at once, so HA learns of a bulb
that stayed lit only by asking it. The callers' real scripts and automations send the first "off" here.
"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fake_home import AL, BULB_GROUP, GROUP, LAMP, LEFT, RIGHT, FakeHome, automation
from home_sim import passes, run_steps

NOON = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
MANUAL_OFF = "input_boolean.bedroom_manual_off"
PRESENCE = "binary_sensor.aqara_fp300_presence"
RETRY = automation("lighting.yaml", "bedroom_lights_off_retry")
TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")
COLOR_TRACK = automation("lighting.yaml", "bedroom_color_track")


class _Restarted(Exception):
    """A new trigger replaced the running retry, as `mode: restart` does."""


def _room(missed: int) -> FakeHome:
    """A lit room where the Right Light misses the next `missed` commands."""
    home = FakeHome(NOON)
    home.light(brightness_pct=45, color_mode="color_temp", color_temp_kelvin=2700)
    home.missed = {RIGHT: missed}
    return home


def _tap(action: str) -> Callable[[FakeHome], None]:
    def press(home: FakeHome) -> None:
        payload = SimpleNamespace(action=action)
        assert home.run_automation(TAP_DIAL, payload_json=payload)

    return press


def _mediator_off(home: FakeHome) -> None:
    home.run_script("bedroom_lights_set", reason="off")


def _blip(home: FakeHome) -> None:
    home.call("light.turn_off", {"entity_id": BULB_GROUP})
    # The blip lights the room for a second first, and that command gets through.
    home.on_sleep = lambda: home.missed.update({RIGHT: 1})
    home.run_script("bedroom_blip")


def _voice_off(home: FakeHome) -> None:
    home.light_command("turn_off", {"entity_id": GROUP}, user_id="daniel")


def _drive(
    home: FakeHome,
    send: Callable[[FakeHome], None],
    while_retrying: Callable[[FakeHome], None] = lambda home: None,
) -> list[str]:
    """Run `send` and then the retry it triggers; returns the target of each resend."""
    triggers: list[SimpleNamespace] = []

    def hear(event: SimpleNamespace) -> None:
        for trigger in RETRY["trigger"]:
            wanted = trigger["event_data"]
            if (event.data.domain, event.data.service) != tuple(wanted.values()):
                continue
            heard = SimpleNamespace(id=trigger["id"], event=event)
            if passes(RETRY["condition"], {**home.context(), "trigger": heard}):
                triggers.append(heard)

    home.on_light_command = hear
    send(home)
    home.attributes[("automation.bedroom_lights_off_retry", "current")] = 1

    def interrupt() -> None:
        while_retrying(home)
        if triggers:
            raise _Restarted

    home.on_sleep = interrupt
    home.calls.clear()
    while triggers:
        trigger = triggers.pop()
        triggers.clear()
        try:
            run_steps(RETRY["action"], home, {"trigger": trigger})
        except _Restarted:
            continue
    return [data["entity_id"] for name, data in home.calls if name == "light.turn_off"]


@pytest.mark.parametrize(
    "send",
    [
        _mediator_off,
        _tap("button_1_press_release"),
        _voice_off,
        _blip,
    ],
)
@pytest.mark.parametrize("missed", [1, 3])
def test_the_off_goes_out_again_until_no_bulb_answers_that_it_is_on(send, missed):
    home = _room(missed)
    assert set(_drive(home, send)) == {BULB_GROUP}
    assert home.lit() == [] and home.really == {}


@pytest.mark.parametrize(("missed", "logged"), [(1, 0), (2, 1), (4, 3)])
def test_a_bulb_still_on_after_a_resend_is_logged(missed, logged):
    home = _room(missed)
    home.bulbs[RIGHT][1]["friendly_name"] = "Right Light"
    _drive(home, _mediator_off)
    lines = [d["message"] for name, d in home.calls if name == "system_log.write"]
    assert lines == ["Bulb still on after two offs: Right Light"] * logged


def test_the_nightlight_off_in_sleep_mode_is_sent_again():
    home = _room(missed=1)
    home.states["input_boolean.bedroom_sleep_mode"] = "on"
    assert _drive(home, _tap("button_2_hold_release")) == [BULB_GROUP]


def test_an_off_that_every_bulb_obeyed_is_sent_once_more():
    """HA cannot tell it from one that a bulb missed."""
    assert _drive(_room(missed=0), _mediator_off) == [BULB_GROUP]


def test_the_retries_are_bounded():
    assert _drive(_room(missed=20), _mediator_off) == [BULB_GROUP] * 11
    assert _drive(_room(missed=20), _voice_off) == [BULB_GROUP] * 11


@pytest.mark.parametrize("target", [GROUP, BULB_GROUP, LAMP])
def test_a_newer_light_command_stops_the_retries(target):
    home = _room(missed=1000)

    def turn_on_after_half_a_minute(home):
        if (home.now - NOON).total_seconds() == 30:
            home.light_command("turn_on", {"entity_id": target, "brightness_pct": 40})

    assert len(_drive(home, _mediator_off, turn_on_after_half_a_minute)) == 2


@pytest.mark.parametrize(
    ("send", "unsent", "expected"),
    [(_voice_off, 1, "on"), (_mediator_off, 1, "off"), (_voice_off, 0, "off")],
)
def test_a_person_s_unsent_off_holds_the_lights_off(send, unsent, expected):
    """bedroom_manual_light_detect sets the hold itself when Zigbee2MQTT sends the first "off"."""
    home = _room(missed=0)
    home.lost_replies = dict.fromkeys((RIGHT, LAMP, LEFT), unsent)
    _drive(home, send)
    assert home.states[MANUAL_OFF] == expected


@pytest.mark.parametrize(
    ("presence", "writes"), [("off", False), ("on", True), ("unavailable", True)]
)
def test_color_tracking_writes_nothing_in_an_empty_room(presence, writes):
    home = _room(missed=0)
    home.states[PRESENCE] = presence
    home.attributes[(AL, "color_temp_kelvin")] = 2900
    assert home.attributes[(AL, "manual_control_color")], "AL is paused"
    assert home.run_automation(COLOR_TRACK) is writes
    assert ("light.turn_on" in [name for name, _ in home.calls]) is writes


@pytest.mark.parametrize(
    ("room_lux", "minutes_since_on", "level"),
    [
        pytest.param("0", 25, 70, id="lost off"),
        pytest.param("55", 25, 45, id="lit"),
        pytest.param("0", 1, 45, id="just lit, and the FP300 lags"),
        pytest.param("unavailable", 25, 45, id="no FP300 reading"),
    ],
)
def test_an_arrival_lights_a_room_that_only_reads_on(room_lux, minutes_since_on, level):
    home = _room(missed=0)
    home.now = home.now.replace(hour=19)
    home.changed[GROUP] = home.now - timedelta(minutes=minutes_since_on)
    home.states["sensor.aqara_fp300_illuminance"] = room_lux
    home.run_script("bedroom_lights_set", reason="presence")
    assert home.levels() == [level] * 3


@pytest.mark.parametrize(
    ("shown", "minutes_since_change", "level"),
    [
        pytest.param({"brightness_pct": 35}, 10, 70, id="lamps on"),
        pytest.param({"brightness": 8}, 10, 29, id="nightlight, so daylight"),
        pytest.param(None, 1, 70, id="lamps just off"),
        pytest.param(None, 10, 29, id="daylight"),
    ],
)
def test_the_automatic_level_ignores_the_lamps_own_light(
    shown, minutes_since_change, level
):
    home = FakeHome(NOON.replace(hour=19))
    if shown:
        home.light(**shown)
    home.changed[GROUP] = home.now - timedelta(minutes=minutes_since_change)
    home.states["sensor.aqara_fp300_illuminance"] = "55"
    _tap("button_1_hold_release")(home)
    assert home.levels() == [level] * 3
