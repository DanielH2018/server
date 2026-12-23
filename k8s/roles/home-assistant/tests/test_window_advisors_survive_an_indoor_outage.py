"""Both bedroom window advisors render their variables step while the AirGradient is down, so
the close advisor still delivers the smoke and rain advice its macro keeps for that case. Each
message names the pollutant that is over its limit, with that pollutant's reading. The smoke
advice sounds through Do Not Disturb only in severe air."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from fake_home import FakeHome, automation
from home_sim import HomeSim
from jinja_harness import render_template

AUTOMATIONS = (
    Path(__file__).resolve().parent.parent
    / "files"
    / "automations"
    / "fan-and-air.yaml"
)
INDOOR_TEMP = "sensor.bedroom_airgradient_one_temperature"
CLEAN = {
    "sensor.outdoor_pm2_5": "5",
    "sensor.outdoor_pm10": "10",
    "sensor.bedroom_airgradient_one_pm2_5": "3",
    "sensor.bedroom_airgradient_one_carbon_dioxide": "600",
    "weather.forecast_home": "sunny",
}


def _variables(automation_id: str) -> dict[str, str]:
    automations = yaml.safe_load(AUTOMATIONS.read_text())
    automation = next(a for a in automations if a.get("id") == automation_id)
    return next(
        step["variables"] for step in automation["action"] if "variables" in step
    )


def _render(automation_id: str, indoor: str, **overrides: str) -> dict[str, str]:
    states = {**CLEAN, INDOOR_TEMP: indoor, **overrides}
    ctx = {
        "states": lambda entity: states.get(entity, "unknown"),
        "state_attr": lambda _entity, _attr: 50,
        "is_state": lambda entity, value: states.get(entity) == value,
    }
    return {
        name: render_template(source, **ctx)
        for name, source in _variables(automation_id).items()
    }


@pytest.mark.parametrize("indoor", ["unavailable", "unknown"])
@pytest.mark.parametrize(
    "automation_id", ["bedroom_window_advisor", "bedroom_window_close_advisor"]
)
def test_the_variables_step_renders_without_an_indoor_reading(automation_id, indoor):
    assert _render(automation_id, indoor)["verdict"] == "none"


@pytest.mark.parametrize(
    ("overrides", "verdict"),
    [
        ({"sensor.outdoor_pm2_5": "80"}, "smoke"),
        ({"weather.forecast_home": "rainy"}, "rain"),
    ],
)
def test_the_close_advisor_keeps_smoke_and_rain_through_the_outage(overrides, verdict):
    assert (
        _render("bedroom_window_close_advisor", "unavailable", **overrides)["verdict"]
        == verdict
    )


def test_the_close_advisor_shows_the_rounded_indoor_reading_when_it_has_one():
    assert _render("bedroom_window_close_advisor", "64.6")["in_temp"] == "65"


WEATHER = "weather.forecast_home"


def _message(automation_id: str, **readings: str) -> str:
    home = FakeHome(datetime(2026, 11, 13, 14, 0, tzinfo=timezone.utc))
    home.states |= {
        WEATHER: "sunny",
        "binary_sensor.window_sensor_contact": "off",
        "binary_sensor.bedroom_co2_high_held": "off",
        "binary_sensor.bedroom_voc_high_held": "off",
        "binary_sensor.outdoor_pm2_5_severe": "off",
        "sensor.bedroom_airgradient_one_temperature": "72",
        "sensor.bedroom_airgradient_one_pm2_5": "3",
        "sensor.bedroom_airgradient_one_carbon_dioxide": "600",
        "sensor.bedroom_airgradient_one_voc_index": "100",
        "sensor.outdoor_pm2_5": "5",
        "sensor.outdoor_pm10": "10",
    }
    home.attributes[(WEATHER, "temperature")] = 65
    for name, state in readings.items():
        (entity,) = [e for e in home.states if e.endswith(name)]
        home.states[entity] = state
    assert home.run_automation(automation("fan-and-air.yaml", automation_id))
    (message,) = [
        data["message"]
        for service, data in home.calls
        if service == "script.bedroom_notify"
    ]
    return message


CO2 = {"bedroom_co2_high_held": "on", "carbon_dioxide": "1200"}
VOC = {"bedroom_voc_high_held": "on", "voc_index": "250"}


@pytest.mark.parametrize(
    ("readings", "named"),
    [
        (CO2, "(CO₂ 1200 ppm)"),
        (VOC, "(VOC index 250)"),
        (CO2 | VOC, "(CO₂ 1200 ppm, VOC index 250)"),
    ],
)
def test_the_open_message_names_what_made_the_air_stale(readings, named):
    assert named in _message("bedroom_window_advisor", **readings)


@pytest.mark.parametrize(
    ("readings", "named"),
    [
        ({"outdoor_pm2_5": "80"}, "(PM2.5 80)"),
        ({"outdoor_pm10": "120"}, "(PM10 120)"),
        ({"outdoor_pm2_5": "80", "outdoor_pm10": "120"}, "(PM2.5 80, PM10 120)"),
    ],
)
def test_the_close_message_names_what_went_over_its_cap(readings, named):
    message = _message(
        "bedroom_window_close_advisor", window_sensor_contact="on", **readings
    )
    assert named in message


@pytest.mark.parametrize(
    ("pm2_5", "pm10", "importance"),
    [
        pytest.param("30", "10", "low", id="moderate"),
        pytest.param("5", "60", "low", id="coarse dust"),
        pytest.param("120", "10", "high", id="severe"),
    ],
)
def test_the_smoke_advice_sounds_through_sleep_only_in_severe_air(
    pm2_5, pm10, importance
):
    home = HomeSim(
        {
            **CLEAN,
            INDOOR_TEMP: "72",
            WEATHER: "cloudy",
            "person.daniel": "home",
            "binary_sensor.window_sensor_contact": "on",
            "input_boolean.bedroom_sleep_mode": "on",
        },
        automations=("bedroom_window_close_advisor",),
        sensors=(),
        scripts=("bedroom_notify",),
    )
    home.set("sensor.outdoor_pm10", pm10)
    home.set("sensor.outdoor_pm2_5", pm2_5)
    sent = [
        d for service, d in home.calls if service == "notify.mobile_app_pixel_9_pro"
    ]
    assert sent[-1]["title"] == "🪟 Close the window"
    assert sent[-1]["data"]["importance"] == importance
