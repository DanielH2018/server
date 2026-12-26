"""The fan keeps working while the AirGradient is out."""

from home_sim import HomeSim

AIRGRADIENT = "sensor.bedroom_airgradient_one_temperature"
FP300 = "sensor.aqara_fp300_temperature"
FAN = "fan.tower_fan"
FAN_LEVEL = "input_number.bedroom_fan_expected_level"
RECONCILE = "automation.bedroom_fan_startup_reconcile"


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
