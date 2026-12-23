"""The "Open a window?" advice is sent once per spell of stale air, however long the spell lasts."""

import pytest
from home_sim import HomeSim

CO2 = "sensor.bedroom_airgradient_one_carbon_dioxide"
INDOOR_TEMP = "sensor.bedroom_airgradient_one_temperature"
OUTDOOR_PM = "sensor.outdoor_pm2_5"
WEATHER = "weather.forecast_home"
PERSON = "person.daniel"
SLEEP_MODE = "input_boolean.bedroom_sleep_mode"
CONTACT = "binary_sensor.window_sensor_contact"
MINUTE = 60
HOUR = 60 * MINUTE


def _mild_outside(home: HomeSim) -> None:
    home.set(WEATHER, "sunny", {"temperature": 65})


@pytest.fixture
def new_home() -> HomeSim:
    home = HomeSim(
        {
            CO2: "600",
            "sensor.bedroom_airgradient_one_voc_index": "100",
            "sensor.bedroom_airgradient_one_pm2_5": "3",
            INDOOR_TEMP: "72",
            OUTDOOR_PM: "5",
            "sensor.outdoor_pm10": "10",
            WEATHER: "sunny",
            PERSON: "home",
            SLEEP_MODE: "off",
            CONTACT: "off",
        },
        automations=("bedroom_window_advisor",),
        sensors=(
            "binary_sensor.bedroom_co2_high_held",
            "binary_sensor.bedroom_voc_high_held",
            "binary_sensor.bedroom_window_opening_would_help",
        ),
    )
    _mild_outside(home)
    return home


@pytest.fixture
def home(new_home: HomeSim) -> HomeSim:
    """A house whose sensors have all settled on `off`."""
    new_home.advance(2 * HOUR)
    return new_home


def _titles(home: HomeSim) -> list[str]:
    return [push["title"] for push in home.pushes()]


STALE = "🪟 Open a window?"
COOL = "🪟 Free cooling"


def _go_stale(home: HomeSim) -> None:
    home.set(CO2, "1200")
    home.advance(10 * MINUTE)


def _outdoor_updates(home: HomeSim) -> None:
    """Three hours of the hourly outdoor reading, all inside the limits."""
    for reading in ("6", "8", "7"):
        home.set(OUTDOOR_PM, reading)
        home.advance(HOUR)


def test_an_outdoor_reading_that_updates_during_a_spell_sends_nothing_more(home):
    _go_stale(home)
    assert _titles(home) == [STALE]
    _outdoor_updates(home)
    assert _titles(home) == [STALE]


@pytest.mark.parametrize(
    ("entity", "blocked", "free"),
    [
        pytest.param(PERSON, "not_home", "home", id="out"),
        pytest.param(SLEEP_MODE, "on", "off", id="asleep"),
        pytest.param(CONTACT, "on", "off", id="window open"),
    ],
)
def test_a_spell_that_starts_while_nobody_can_open_the_window_sends_once_afterwards(
    home, entity, blocked, free
):
    home.set(entity, blocked)
    _go_stale(home)
    home.advance(3 * HOUR)
    assert _titles(home) == []
    home.set(entity, free)
    home.advance(10 * MINUTE)
    assert _titles(home) == [STALE]


@pytest.mark.parametrize(
    ("entity", "blocked", "free"),
    [
        pytest.param(PERSON, "not_home", "home", id="leaving"),
        pytest.param(SLEEP_MODE, "on", "off", id="going to bed"),
        pytest.param(CONTACT, "on", "off", id="opening the window"),
    ],
)
def test_an_interruption_during_a_spell_does_not_start_a_second_one(
    home, entity, blocked, free
):
    _go_stale(home)
    home.set(entity, blocked)
    home.advance(3 * HOUR)
    home.set(entity, free)
    _outdoor_updates(home)
    assert _titles(home) == [STALE]


def test_a_restart_during_a_spell_sends_nothing(home):
    """CO2 is inside its band, where a threshold sensor reads off after a start."""
    _go_stale(home)
    home.set(CO2, "950")
    home.restart({OUTDOOR_PM: "unavailable"})
    home.advance(MINUTE)
    _mild_outside(home)
    home.set(OUTDOOR_PM, "5")
    home.advance(3 * HOUR)
    home.set(CO2, "1200")
    home.advance(HOUR)
    assert _titles(home) == [STALE]


def test_a_spell_right_after_the_first_start_sends_one_message(new_home):
    _go_stale(new_home)
    _outdoor_updates(new_home)
    assert _titles(new_home) == [STALE]


def test_an_unavailable_outdoor_reading_does_not_end_the_spell(home):
    _go_stale(home)
    home.set(OUTDOOR_PM, "unavailable")
    home.advance(3 * HOUR)
    home.set(OUTDOOR_PM, "5")
    home.advance(HOUR)
    assert _titles(home) == [STALE]


def test_air_that_clears_and_goes_stale_again_sends_one_new_message(home):
    _go_stale(home)
    home.set(CO2, "600")
    home.advance(2 * HOUR)
    _go_stale(home)
    _outdoor_updates(home)
    assert _titles(home) == [STALE, STALE]


def test_one_outdoor_reading_over_its_cap_does_not_start_a_new_spell(home):
    _go_stale(home)
    home.set(OUTDOOR_PM, "26")
    home.advance(HOUR + 10 * MINUTE)
    home.set(OUTDOOR_PM, "24")
    home.advance(HOUR)
    assert _titles(home) == [STALE]


def test_a_temperature_past_the_limit_for_under_five_minutes_sends_nothing(home):
    home.set(INDOOR_TEMP, "79")
    home.set(OUTDOOR_PM, "6")
    home.advance(4 * MINUTE)
    home.set(INDOOR_TEMP, "77")
    home.advance(HOUR)
    assert _titles(home) == []


def test_stale_air_that_turns_into_free_cooling_sends_nothing_more(home):
    _go_stale(home)
    home.set(INDOOR_TEMP, "82")
    home.set(CO2, "600")
    _outdoor_updates(home)
    assert _titles(home) == [STALE]


def test_a_warm_room_with_cooler_air_outside_gets_the_cooling_message(home):
    home.set(INDOOR_TEMP, "82")
    home.advance(3 * HOUR)
    assert _titles(home) == [COOL]
