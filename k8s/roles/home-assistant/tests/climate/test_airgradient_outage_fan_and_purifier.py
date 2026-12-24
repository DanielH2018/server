"""The fan and the purifier keep working while the AirGradient is out."""

import pytest
from home_sim import HomeSim

AIRGRADIENT = "sensor.bedroom_airgradient_one_temperature"
FP300 = "sensor.aqara_fp300_temperature"
FAN = "fan.tower_fan"
FAN_LEVEL = "input_number.bedroom_fan_expected_level"
PM2_5 = "sensor.bedroom_airgradient_one_pm2_5"
VOC = "sensor.bedroom_airgradient_one_voc_index"
PRESENCE = "binary_sensor.aqara_fp300_presence"
PURIFIER = "switch.air_purifier"
RECONCILE = "automation.bedroom_fan_startup_reconcile"
MINUTE = 60


def _fan_home(airgradient: str, fp300: str) -> HomeSim:
    return HomeSim(
        {
            AIRGRADIENT: airgradient,
            FP300: fp300,
            FAN: "off",
            "person.daniel": "home",
            "input_boolean.bedroom_fan_manual": "off",
        },
        automations=("bedroom_fan_temperature",),
        sensors=("sensor.bedroom_fan_control_temperature",),
        scripts=("bedroom_apply_fan",),
    )


def test_bedtime_sets_the_fan_from_the_fp300_as_the_airgradient_would():
    outage = _fan_home("unavailable", "76.0")
    outage.call("script.bedroom_apply_fan", {})
    normal = _fan_home("78.0", "76.0")
    normal.call("script.bedroom_apply_fan", {})
    assert outage.state(FAN) == "on"
    assert outage.state(FAN_LEVEL) == normal.state(FAN_LEVEL) == "5"


def test_the_fan_follows_the_fp300_through_an_outage():
    home = _fan_home("78.0", "76.0")
    home.set(AIRGRADIENT, "unavailable")
    home.set(FP300, "80.0")
    assert home.state(FAN_LEVEL) == "8"


def test_no_reading_drives_the_fan_until_the_startup_reconcile_is_done():
    home = _fan_home("unavailable", "78.0")
    home.set(RECONCILE, "on", {"current": 1})
    home.set(AIRGRADIENT, "80.0")
    home.set(AIRGRADIENT, "80.1")
    assert home.calls == []
    home.set(RECONCILE, "on", {"current": 0})
    home.set(AIRGRADIENT, "80.2")
    assert home.state(FAN_LEVEL) == "7"


def test_the_fan_is_left_alone_when_neither_sensor_reads():
    home = _fan_home("unavailable", "unavailable")
    home.call("script.bedroom_apply_fan", {})
    assert [service for service, _ in home.calls] == ["script.bedroom_apply_fan"]


@pytest.fixture
def purifier_home() -> HomeSim:
    home = HomeSim(
        {
            PM2_5: "5",
            VOC: "100",
            PRESENCE: "on",
            PURIFIER: "on",
            "input_boolean.bedroom_sleep_mode": "off",
            "binary_sensor.bedroom_purifier_hold": "off",
        },
        automations=("bedroom_air_purifier_presence",),
        sensors=(
            "binary_sensor.bedroom_pm2_5_high_held",
            "binary_sensor.bedroom_voc_high_held",
        ),
    )
    home.advance(MINUTE)
    return home


def _airgradient(home: HomeSim, pm2_5: str, voc: str) -> None:
    home.set(PM2_5, pm2_5)
    home.set(VOC, voc)
    home.advance(MINUTE)


def _leave(home: HomeSim) -> None:
    home.set(PRESENCE, "off")
    home.advance(6 * MINUTE)


def test_an_empty_room_stops_the_purifier_in_an_outage_after_a_clean_reading(
    purifier_home,
):
    _airgradient(purifier_home, "unavailable", "unavailable")
    _leave(purifier_home)
    assert purifier_home.state(PURIFIER) == "off"


def test_the_purifier_runs_through_an_outage_after_a_dirty_reading_until_it_reads_clean(
    purifier_home,
):
    _airgradient(purifier_home, "50", "100")
    _airgradient(purifier_home, "unavailable", "unavailable")
    _leave(purifier_home)
    assert purifier_home.state(PURIFIER) == "on"
    _airgradient(purifier_home, "5", "100")
    assert purifier_home.state(PURIFIER) == "off"
