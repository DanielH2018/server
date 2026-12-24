"""The unexpected-occupancy alert fires for a presence that began while the FP300 was out."""

import pytest
from home_sim import HomeSim

PRESENCE = "binary_sensor.aqara_fp300_presence"
PERSON = "person.daniel"
MINUTE = 60


@pytest.fixture
def home() -> HomeSim:
    home = HomeSim(
        {PRESENCE: "off", PERSON: "home"},
        automations=("bedroom_unexpected_occupancy",),
        sensors=("binary_sensor.bedroom_presence_held",),
    )
    home.set(PERSON, "not_home")
    home.advance(10 * MINUTE)
    return home


def _presence(home: HomeSim, state: str, then: int = MINUTE) -> None:
    home.set(PRESENCE, state)
    home.advance(then)


def test_a_presence_that_began_during_an_outage_alerts_once(home):
    _presence(home, "unavailable", then=60 * MINUTE)
    _presence(home, "on")
    assert len(home.pushes()) == 1


def test_an_outage_of_a_room_already_occupied_does_not_alert_again(home):
    _presence(home, "on")
    _presence(home, "unavailable", then=60 * MINUTE)
    _presence(home, "on")
    assert len(home.pushes()) == 1


def test_a_presence_shorter_than_the_hold_pushes_nothing(home):
    _presence(home, "on", then=20)
    _presence(home, "off")
    assert home.calls == []


def test_a_presence_seen_right_after_a_restart_pushes_nothing(home):
    """The restored "away" can be older than an arrival."""
    home.restart({PRESENCE: "on"})
    home.advance(10 * MINUTE)
    assert home.calls == []


def test_an_outage_while_home_pushes_nothing(home):
    home.set(PERSON, "home")
    _presence(home, "unavailable", then=60 * MINUTE)
    _presence(home, "on")
    assert home.calls == []
