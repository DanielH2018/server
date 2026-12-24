"""Sleep starts the white noise over a fan "off" that is more than 30 minutes old.

A newer "off", one whose age a restart lost, and a speed set by hand all hold for the night. An "off"
that Sleep kept holds until 2 hours after that Sleep ends.
"""

from types import SimpleNamespace

import pytest
from fake_home import automation
from home_sim import HomeSim, passes, run_steps

FAN = "fan.tower_fan"
MANUAL = "input_boolean.bedroom_fan_manual"
SLEEP = "input_boolean.bedroom_sleep_mode"
HELD_UNTIL = "input_text.bedroom_fan_off_held_until"
LEVEL = "input_number.bedroom_fan_expected_level"
WATCH = "binary_sensor.pixel_watch_3_bedtime_mode"
MINUTE = 60
TAP_DIAL = automation("lighting.yaml", "bedroom_tap_dial_control")
BUTTONS = automation("alerts.yaml", "bedroom_notification_action")


class Bedroom(HomeSim):
    """A cool room at home, with the fan on by itself, whose helpers survive a kill only if saved."""

    def __init__(self):
        super().__init__(
            {
                FAN: "on",
                MANUAL: "off",
                SLEEP: "off",
                HELD_UNTIL: "unknown",
                LEVEL: "2",
                WATCH: "off",
                "person.daniel": "home",
                "light.bedroom_lights": "off",
                "sensor.bedroom_fan_control_temperature": "68",
            },
            automations=(
                "bedroom_fan_off_stamp",
                "bedroom_fan_manual_detect",
                "bedroom_fan_temperature",
                "bedroom_sleep_mode_fan",
                "bedroom_bedtime",
            ),
            sensors=(),
            scripts=(
                "bedroom_apply_fan",
                "bedroom_fan_set",
                "bedroom_fan_nudge",
                "bedroom_fan_stamp_off",
                "bedroom_fan_end_old_off",
                "bedroom_bedtime",
                "bedroom_exit_sleep",
            ),
        )
        self.set(FAN, "on", {"percentage": 22})
        self.saved: dict[str, str] = {}

    def call(self, service: str, data: dict) -> None:
        if service.startswith("fan.") and self.state(FAN) == "unavailable":
            return
        super().call(service, data)
        if service == "homeassistant.save_persistent_states":
            self.saved = {
                helper: self.state(helper) for helper in (MANUAL, HELD_UNTIL, LEVEL)
            }

    def kill(self) -> None:
        """Kill Home Assistant and start it again; the fan reconnects after the start."""
        fan = self.state(FAN)
        self.restart(while_down={**self.saved, FAN: "unavailable"})
        self.set(FAN, fan, {"percentage": 22})

    def fire(self, config: dict, **trigger) -> None:
        scope = {"trigger": SimpleNamespace(**trigger)}
        assert passes(config.get("condition", []), {**self.context(), **scope})
        run_steps(config["action"], self, scope)


def _press(home: Bedroom, action: str) -> None:
    home.fire(TAP_DIAL, payload_json=SimpleNamespace(action=action))


def _one_press(home: Bedroom) -> None:
    _press(home, "button_2_press_release")


def _watch(home: Bedroom) -> None:
    home.set(WATCH, "off")
    home.set(WATCH, "on")


def _prompt_button(home: Bedroom) -> None:
    data = SimpleNamespace(action="BEDROOM_START_BEDTIME")
    home.fire(BUTTONS, event=SimpleNamespace(data=data))


def _sleep_switch(home: Bedroom) -> None:
    home.set(SLEEP, "on", user_id="daniel")


def _hold_button_3(home: Bedroom) -> None:
    _press(home, "button_3_hold_release")


def _dial_to_zero(home: Bedroom) -> None:
    for _ in range(2):
        home.call("script.bedroom_fan_nudge", {"delta": -1})


def _dial_up(home: Bedroom) -> None:
    home.call("script.bedroom_fan_nudge", {"delta": 1})


def _voice(home: Bedroom) -> None:
    home.set(FAN, "off", user_id="daniel")


def _leave_home_with_a_hand_speed(home: Bedroom) -> None:
    _dial_up(home)
    home.advance(60 * MINUTE)
    home.call("script.bedroom_fan_set", {"reason": "off"})


def _override_switch(home: Bedroom) -> None:
    home.call("script.bedroom_fan_set", {"reason": "off"})
    home.set(MANUAL, "on", user_id="daniel")


@pytest.mark.parametrize(
    "start_sleep", [_one_press, _watch, _prompt_button, _sleep_switch]
)
@pytest.mark.parametrize(
    ("age", "fan"),
    [
        pytest.param(30 * MINUTE - 1, "off", id="just under 30 min"),
        pytest.param(30 * MINUTE, "off", id="30 min"),
        pytest.param(30 * MINUTE + 1, "on", id="just over 30 min"),
    ],
)
def test_sleep_starts_the_fan_over_an_off_older_than_30_minutes(start_sleep, age, fan):
    home = Bedroom()
    _hold_button_3(home)
    home.advance(age)
    start_sleep(home)
    assert home.state(SLEEP) == "on"
    assert home.state(FAN) == fan


@pytest.mark.parametrize(
    "switch_off",
    [_dial_to_zero, _voice, _leave_home_with_a_hand_speed, _override_switch],
)
def test_every_way_to_switch_the_fan_off_has_an_age(switch_off):
    home = Bedroom()
    switch_off(home)
    assert (home.state(FAN), home.state(MANUAL)) == ("off", "on")
    home.advance(31 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "on"


@pytest.mark.parametrize("again", [_hold_button_3, _dial_to_zero])
def test_a_second_off_on_a_fan_that_is_off_counts_from_then(again):
    home = Bedroom()
    _hold_button_3(home)
    home.advance(3 * 60 * MINUTE)
    again(home)
    home.advance(5 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "off"


@pytest.mark.parametrize("start_sleep", [_one_press, _sleep_switch])
def test_a_hand_set_speed_stays_whatever_its_age(start_sleep):
    home = Bedroom()
    _dial_up(home)
    home.advance(5 * 60 * MINUTE)
    start_sleep(home)
    assert home.state(LEVEL) == "3"
    assert home.state(MANUAL) == "on"


@pytest.mark.parametrize("start_sleep", [_one_press, _watch, _sleep_switch])
def test_an_off_is_as_old_after_a_restart_as_before_it(start_sleep):
    home = Bedroom()
    _hold_button_3(home)
    home.advance(20 * MINUTE)
    home.kill()
    home.advance(9 * MINUTE)
    recent = home.state(MANUAL), home.state(FAN)
    home.advance(2 * MINUTE)
    start_sleep(home)
    assert recent == ("on", "off")
    assert home.state(FAN) == "on"


def test_a_recent_off_holds_through_a_restart():
    home = Bedroom()
    _hold_button_3(home)
    home.kill()
    home.advance(20 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "off"


@pytest.mark.parametrize("lost", ["unknown", ""])
def test_an_off_whose_age_a_restart_lost_holds(lost):
    home = Bedroom()
    _hold_button_3(home)
    home.restart(while_down={HELD_UNTIL: lost})
    home.advance(3 * 60 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "off"


def test_an_off_given_while_home_assistant_was_down_holds():
    home = Bedroom()
    _hold_button_3(home)
    home.advance(60 * MINUTE)
    _dial_up(home)
    home.restart(while_down={FAN: "off"})
    home.advance(3 * 60 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "off"


@pytest.mark.parametrize("again", [_one_press, _watch])
def test_an_off_given_during_sleep_holds_when_bedtime_runs_again(again):
    home = Bedroom()
    _one_press(home)
    _hold_button_3(home)
    home.advance(2 * 60 * MINUTE)
    again(home)
    assert home.state(FAN) == "off"


def _off_before_sleep(home: Bedroom) -> None:
    _hold_button_3(home)
    home.advance(10 * MINUTE)
    _one_press(home)


def _off_during_sleep(home: Bedroom) -> None:
    _one_press(home)
    home.advance(10 * MINUTE)
    _hold_button_3(home)


def _off_of_unknown_age(home: Bedroom) -> None:
    _hold_button_3(home)
    home.saved[HELD_UNTIL] = "unknown"
    home.kill()
    _one_press(home)


SLEPT_OFFS = pytest.mark.parametrize(
    "switch_off", [_off_before_sleep, _off_during_sleep, _off_of_unknown_age]
)


@SLEPT_OFFS
@pytest.mark.parametrize("start_sleep", [_one_press, _watch, _sleep_switch])
@pytest.mark.parametrize(
    ("awake", "fan"),
    [
        pytest.param(5 * MINUTE, "off", id="up for 5 min"),
        pytest.param(120 * MINUTE, "off", id="up for 2 h"),
        pytest.param(120 * MINUTE + 1, "on", id="up for over 2 h"),
        pytest.param(9 * 60 * MINUTE, "on", id="a nap"),
    ],
)
def test_an_off_that_sleep_kept_holds_until_2_hours_after_it(
    switch_off, start_sleep, awake, fan
):
    home = Bedroom()
    switch_off(home)
    home.advance(5 * 60 * MINUTE)
    _press(home, "button_1_press_release")
    assert (home.state(SLEEP), home.state(FAN)) == ("off", "off")
    home.advance(awake)
    start_sleep(home)
    assert home.state(FAN) == fan


@SLEPT_OFFS
def test_an_off_that_sleep_kept_is_as_old_after_a_restart(switch_off):
    home = Bedroom()
    switch_off(home)
    _press(home, "button_1_press_release")
    home.kill()
    home.advance(110 * MINUTE)
    kept = home.state(MANUAL)
    home.advance(10 * MINUTE)
    _one_press(home)
    assert kept == "on"
    assert home.state(FAN) == "on"


@pytest.mark.parametrize("start_sleep", [_one_press, _watch, _sleep_switch])
@pytest.mark.parametrize(
    ("age", "fan"),
    [
        pytest.param(5 * 60 * MINUTE, "on", id="old"),
        pytest.param(10 * MINUTE, "off", id="recent"),
    ],
)
def test_an_off_is_judged_while_the_fan_is_unavailable(start_sleep, age, fan):
    home = Bedroom()
    _hold_button_3(home)
    home.advance(age)
    home.set(FAN, "unavailable")
    start_sleep(home)
    home.advance(5 * MINUTE)
    home.set(FAN, "off")
    home.set("sensor.bedroom_fan_control_temperature", "68.4")
    assert home.state(FAN) == fan


def test_an_off_given_while_the_fan_is_unavailable_has_an_age():
    home = Bedroom()
    home.set(FAN, "unavailable")
    _hold_button_3(home)
    home.set(FAN, "off")
    home.advance(31 * MINUTE)
    _one_press(home)
    assert home.state(FAN) == "on"


@pytest.mark.parametrize("start_sleep", [_one_press, _watch, _sleep_switch])
def test_a_hand_set_speed_stays_when_the_fan_is_unavailable_at_sleep(start_sleep):
    home = Bedroom()
    _dial_up(home)
    home.advance(5 * 60 * MINUTE)
    home.set(FAN, "unavailable")
    start_sleep(home)
    home.set(FAN, "on", {"percentage": 33})
    home.set("sensor.bedroom_fan_control_temperature", "68.4")
    assert (home.state(MANUAL), home.state(HELD_UNTIL)) == ("on", "")
    assert home.state(LEVEL) == "3"
