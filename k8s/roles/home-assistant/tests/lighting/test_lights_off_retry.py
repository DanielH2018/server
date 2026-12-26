"""A bulb whose reply to "off" was lost gets the "off" again, and never leaves an arrival in the dark.

Zigbee2MQTT publishes no state when a bulb's reply is lost, so HA keeps the bulb `on` in a dark room.
The callers' real scripts and automations send the first "off" here.
"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fake_home import AL, GROUP, LAMP, LEFT, RIGHT, FakeHome, automation
from home_sim import passes, run_steps

NOON = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
MANUAL_OFF = "input_boolean.bedroom_manual_off"
PRESENCE = "binary_sensor.aqara_fp300_presence"
RETRY = automation("lighting.yaml", "bedroom_lights_off_retry")
TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")
COLOR_TRACK = automation("lighting.yaml", "bedroom_color_track")


class _Restarted(Exception):
    """A new trigger replaced the running retry, as `mode: restart` does."""


def _room(lost: int) -> FakeHome:
    """A lit room where the Right Light's next `lost` replies go missing."""
    home = FakeHome(NOON)
    home.light(brightness_pct=45, color_mode="color_temp", color_temp_kelvin=2700)
    home.lost_replies = {RIGHT: lost}
    return home


def _tap(action: str) -> Callable[[FakeHome], None]:
    def press(home: FakeHome) -> None:
        payload = SimpleNamespace(action=action)
        assert home.run_automation(TAP_DIAL, payload_json=payload)

    return press


def _mediator_off(home: FakeHome) -> None:
    home.run_script("bedroom_lights_set", reason="off")


def _blip(home: FakeHome) -> None:
    home.call("light.turn_off", {"entity_id": [RIGHT, LAMP, LEFT]})
    # The blip lights the room for a second first, and that command gets through.
    home.on_sleep = lambda: home.lost_replies.update({RIGHT: 1})
    home.run_script("bedroom_blip")


def _voice_off(home: FakeHome) -> None:
    home.light_command("turn_off", {"entity_id": GROUP}, user_id="daniel")


def _drive(
    home: FakeHome,
    send: Callable[[FakeHome], None],
    while_retrying: Callable[[FakeHome], None] = lambda home: None,
) -> list[list[str]]:
    """Run `send` and then the retry it triggers; returns the bulbs of each resend."""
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
    ],
)
@pytest.mark.parametrize("lost", [1, 3])
def test_the_off_is_sent_again_to_the_bulb_that_still_reads_on(send, lost):
    home = _room(lost)
    assert _drive(home, send) == [[RIGHT]] * lost
    assert home.lit() == []


def test_the_nightlight_off_in_sleep_mode_is_sent_again():
    home = _room(lost=1)
    home.states["input_boolean.bedroom_sleep_mode"] = "on"
    assert _drive(home, _tap("button_2_hold_release")) == [[RIGHT]]


def test_the_blip_s_off_is_sent_again():
    home = _room(lost=0)
    assert _drive(home, _blip) == [[RIGHT]]
    assert home.lit() == []


def test_an_off_that_every_bulb_confirms_is_not_sent_again():
    assert _drive(_room(lost=0), _mediator_off) == []


@pytest.mark.parametrize("bulbs", [[RIGHT], [RIGHT, LAMP, LEFT]])
def test_the_retries_are_bounded(bulbs):
    """A resend that names all three bulbs must not count as a new "off" of the group."""
    home = _room(lost=0)
    home.lost_replies = dict.fromkeys(bulbs, 20)
    assert _drive(home, _mediator_off) == [bulbs] * 11
    assert (home.now - NOON).total_seconds() == 120


@pytest.mark.parametrize("target", [GROUP, LAMP])
def test_a_newer_light_command_stops_the_retries(target):
    home = _room(lost=1000)

    def turn_on_after_half_a_minute(home):
        if (home.now - NOON).total_seconds() == 30:
            home.light_command("turn_on", {"entity_id": target, "brightness_pct": 40})

    assert len(_drive(home, _mediator_off, turn_on_after_half_a_minute)) == 2


@pytest.mark.parametrize(
    ("send", "lost", "expected"),
    [(_voice_off, 1, "on"), (_mediator_off, 1, "off"), (_voice_off, 0, "off")],
)
def test_a_person_s_lost_off_holds_the_lights_off(send, lost, expected):
    """bedroom_manual_light_detect sets the hold itself when the first "off" is confirmed."""
    home = _room(lost)
    _drive(home, send)
    assert home.states[MANUAL_OFF] == expected


@pytest.mark.parametrize(
    ("presence", "writes"), [("off", False), ("on", True), ("unavailable", True)]
)
def test_color_tracking_writes_nothing_in_an_empty_room(presence, writes):
    home = _room(lost=0)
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
    home = _room(lost=0)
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
