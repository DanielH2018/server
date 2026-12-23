"""Bedtime: the routine fades only lights that are already on, a sleeper gets no too-bright blip, and
the 20:00 prompt fires on every night that has no wind-down of its own still ahead.

The watch's Bedtime mode usually fires after the Tap Dial has turned the room off. An
unconditional `scene.turn_on` of `scene.bedroom_nightlight` turns the group ON, so the bedtime
routine relit a dark bedroom to amber 3% on most nights.

A tap on the Tap Dial's Sleep button runs the same routine, and leaves the lights off about 20 s later.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fake_home import GROUP, LAMP, FakeHome, automation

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
    assert pause in [step.get("service") for step in fade["then"]]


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


EVENING = datetime(2027, 2, 8, 22, tzinfo=timezone.utc)
SLEEP_MODE = "input_boolean.bedroom_sleep_mode"
MANUAL_OFF = "input_boolean.bedroom_manual_off"
TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")
BEDTIME = automation("wake-and-sleep.yaml", "bedroom_bedtime")
HAND = automation("lighting.yaml", "bedroom_wake_hand_level_detect")
AMBER = 8  # of 255, the nightlight's 3%


def _press(home: FakeHome, action: str) -> None:
    assert home.run_automation(TAP_DIAL, payload_json=SimpleNamespace(action=action))


def _tap(home: FakeHome) -> None:
    _press(home, "button_2_press_release")


def _hold(home: FakeHome) -> None:
    _press(home, "button_2_hold_release")


def _button_1(home: FakeHome) -> None:
    _press(home, "button_1_press_release")


def _watch_bedtime(home: FakeHome) -> None:
    assert home.run_automation(BEDTIME)


def _voice(**level: object) -> Callable[[FakeHome], None]:
    def ask(home: FakeHome) -> None:
        home.on_light_command = lambda event: home.run_automation(HAND, event=event)
        home.light_command("turn_on", {"entity_id": GROUP, **level}, user_id="daniel")
        home.on_light_command = lambda event: None

    return ask


def _light_dial(home: FakeHome) -> None:
    home.states["timer.bedroom_light_dial"] = "active"
    _press(home, "dial_rotate_right_step")


def _air_alert(home: FakeHome) -> None:
    home.run_script("bedroom_alert_pulse")


def _bulb_rejoins(home: FakeHome) -> None:
    """The last write of bedroom_bulb_rejoin_sync, which copies a peer to the bulb that came back."""
    home.call("light.turn_on", {"entity_id": LAMP, "brightness": AMBER})


def _lit_room() -> FakeHome:
    home = FakeHome(EVENING)
    home.light(brightness_pct=35, color_temp_kelvin=2700)
    return home


def _fades(home: FakeHome) -> list[int]:
    return [
        data["transition"]
        for service, data in home.calls
        if service == "scene.turn_on" and "transition" in data
    ]


def _during_the_fade(home: FakeHome, *acts: Callable[[FakeHome], None]) -> None:
    """Tap, then do one act every 5 s."""
    waiting = list(acts)

    def act() -> None:
        passed = (home.now - EVENING).total_seconds()
        if waiting and passed >= 5 * (len(acts) - len(waiting) + 1):
            waiting.pop(0)(home)

    home.on_sleep = act
    _tap(home)
    while waiting:
        home.delay(1)


def test_a_tap_fades_a_lit_room_and_leaves_it_dark():
    home = _lit_room()
    _tap(home)
    assert _fades(home) == [20]
    assert (home.now - EVENING).total_seconds() == 20
    assert home.lit() == []
    assert home.states[SLEEP_MODE] == "on"
    assert home.states[MANUAL_OFF] == "off", "presence would not light the next evening"
    assert "script.bedroom_apply_fan" in [service for service, _ in home.calls]


def test_a_tap_in_a_dark_room_sends_the_lights_nothing():
    home = FakeHome(EVENING)
    _tap(home)
    services = [service for service, _ in home.calls]
    assert not [s for s in services if s.startswith(("light.", "scene."))]
    assert home.states[SLEEP_MODE] == "on"


def test_a_hold_after_the_lights_went_off_brings_the_amber_light():
    home = _lit_room()
    _tap(home)
    _hold(home)
    assert home.bulbs[LAMP][1]["brightness"] == AMBER


@pytest.mark.parametrize(
    "acts",
    [
        pytest.param([_hold, _hold], id="a hold puts them out, another lights amber"),
        pytest.param([_button_1, _button_1], id="button 1 off, then on"),
        pytest.param([_voice()], id="a bare on by voice"),
        pytest.param([_voice(brightness_pct=50)], id="a level by voice"),
        pytest.param([_light_dial], id="the light dial"),
    ],
)
def test_a_light_chosen_during_the_fade_stays_on(acts):
    home = _lit_room()
    _during_the_fade(home, *acts)
    home.delay(60)
    assert len(home.lit()) == 3


@pytest.mark.parametrize(
    ("act", "off_after"),
    [
        pytest.param(_tap, 25, id="a second tap"),
        pytest.param(_hold, 20, id="a hold"),
        pytest.param(_watch_bedtime, 20, id="the watch's Bedtime mode"),
        pytest.param(_air_alert, 23, id="the restore of a red alert flash"),
        pytest.param(_bulb_rejoins, 20, id="the repair of a bulb that rejoins"),
    ],
)
def test_the_lights_still_go_out_after(act, off_after):
    """FakeHome runs an act inside the wait, so the flash's own 3 s add to it."""
    home = _lit_room()
    _during_the_fade(home, act)
    assert home.lit() == []
    assert (home.now - EVENING).total_seconds() == off_after
    assert 1800 not in _fades(home)


def test_the_watch_fades_over_half_an_hour_and_leaves_the_amber_light_on():
    home = _lit_room()
    _watch_bedtime(home)
    assert _fades(home) == [1800]
    home.delay(3600)
    assert home.bulbs[LAMP][1]["brightness"] == AMBER


def test_a_tap_replaces_a_bedtime_routine_that_waits_on_the_fan():
    """FakeHome runs no script modes, and a `single` script drops the tap while the fan answers."""
    routine = yaml.safe_load(SCRIPTS.read_text())["bedroom_bedtime"]
    assert "bedroom_apply_fan" in str(routine["sequence"][-1])
    assert routine["mode"] == "restart"
