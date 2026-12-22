"""The window reminder and its recovery follow the window, not the contact sensor's outages."""

import pytest
from home_sim import HomeSim

CONTACT = "binary_sensor.window_sensor_contact"
MINUTE = 60


@pytest.fixture
def home() -> HomeSim:
    home = HomeSim(
        {CONTACT: "off"},
        automations=("bedroom_window_left_open",),
        sensors=("binary_sensor.bedroom_window_left_open",),
    )
    home.advance(MINUTE)
    return home


def _contact(home: HomeSim, state: str, minutes: int) -> None:
    home.set(CONTACT, state)
    home.advance(minutes * MINUTE)


def _counts(home: HomeSim) -> tuple[int, int]:
    return len(home.pushes()), len(home.pushes(recovery=True))


def test_a_shut_window_pushes_nothing_when_the_contact_returns(home):
    _contact(home, "unavailable", 15)
    _contact(home, "off", 20)
    assert home.calls == []


def test_a_window_shut_during_an_outage_clears_the_reminder(home):
    _contact(home, "on", 16)
    assert _counts(home) == (1, 0)
    _contact(home, "unavailable", 60)
    assert _counts(home) == (1, 0)
    _contact(home, "off", 1)
    assert _counts(home) == (1, 1)


def test_a_window_still_open_after_an_outage_is_not_reported_again(home):
    _contact(home, "on", 16)
    _contact(home, "unavailable", 60)
    _contact(home, "on", 60)
    assert _counts(home) == (1, 0)


def test_a_window_opened_for_ten_minutes_pushes_nothing(home):
    _contact(home, "on", 10)
    _contact(home, "off", 30)
    assert home.calls == []


def test_a_window_open_across_a_restart_is_still_reported(home):
    _contact(home, "on", 10)
    home.restart()
    home.advance(16 * MINUTE)
    assert _counts(home) == (1, 0)


def test_a_window_shut_while_ha_is_down_clears_the_reminder(home):
    _contact(home, "on", 16)
    home.restart({CONTACT: "off"})
    home.advance(MINUTE)
    assert _counts(home) == (1, 1)
