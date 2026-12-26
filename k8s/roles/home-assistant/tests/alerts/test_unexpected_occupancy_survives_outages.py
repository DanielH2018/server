"""The unexpected-occupancy alert waits 5 minutes, then fires once if the room is still occupied and
the phone still away, whatever an FP300 outage or a Home Assistant restart does meanwhile."""

import pytest
from home_sim import HomeSim

PRESENCE = "binary_sensor.aqara_fp300_presence"
PERSON = "person.daniel"
MINUTE = 60
HOLD = 30
WAIT = 5 * MINUTE


@pytest.fixture
def home() -> HomeSim:
    home = HomeSim(
        {PRESENCE: "off", PERSON: "home"},
        automations=("bedroom_unexpected_occupancy",),
        sensors=(
            "binary_sensor.bedroom_presence_held",
            "binary_sensor.bedroom_presence_while_away",
            "binary_sensor.bedroom_occupied_while_away",
        ),
    )
    home.set(PERSON, "not_home")
    home.advance(10 * MINUTE)
    return home


def _presence(home: HomeSim, state: str, then: int = HOLD + WAIT) -> None:
    home.set(PRESENCE, state)
    home.advance(then)


def test_a_presence_that_outlasts_the_wait_alerts_once(home):
    _presence(home, "on", then=HOLD + WAIT - 1)
    assert home.calls == []
    home.advance(60 * MINUTE)
    (push,) = home.pushes()
    assert push["message"] == "Motion detected in the bedroom while you're away."


def test_a_phone_that_comes_home_during_the_wait_pushes_nothing(home):
    _presence(home, "on", then=2 * MINUTE)
    home.set(PERSON, "home")
    home.advance(60 * MINUTE)
    assert home.calls == []


def test_a_room_that_empties_during_the_wait_pushes_nothing(home):
    _presence(home, "on", then=2 * MINUTE)
    _presence(home, "off", then=60 * MINUTE)
    assert home.calls == []


def test_a_room_that_empties_and_fills_again_starts_the_wait_over(home):
    _presence(home, "on", then=4 * MINUTE)
    _presence(home, "off", then=MINUTE)
    _presence(home, "on", then=HOLD + WAIT - 1)
    assert home.calls == []
    home.advance(1)
    assert len(home.pushes()) == 1


def test_a_move_between_two_away_zones_does_not_restart_the_wait(home):
    _presence(home, "on", then=4 * MINUTE)
    home.set(PERSON, "Work")
    home.advance(2 * MINUTE)
    assert len(home.pushes()) == 1


def test_a_restart_during_the_wait_starts_it_over(home):
    _presence(home, "on", then=4 * MINUTE)
    home.restart()
    home.advance(4 * MINUTE)
    assert home.calls == []
    home.advance(MINUTE)
    assert len(home.pushes()) == 1


def test_a_phone_that_came_home_while_ha_was_down_pushes_nothing(home):
    _presence(home, "on", then=4 * MINUTE)
    home.restart({PERSON: "home"})
    home.advance(60 * MINUTE)
    assert home.calls == []


def test_a_restart_after_the_alert_does_not_alert_again(home):
    _presence(home, "on")
    home.restart()
    home.advance(60 * MINUTE)
    assert len(home.pushes()) == 1


def test_a_phone_that_reads_away_from_a_room_already_occupied_pushes_nothing(home):
    home.set(PERSON, "home")
    _presence(home, "on")
    home.set(PERSON, "not_home")
    home.advance(60 * MINUTE)
    assert home.calls == []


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
