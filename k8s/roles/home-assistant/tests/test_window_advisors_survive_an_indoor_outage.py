"""Both bedroom window advisors render their variables step while the AirGradient is down, so
the close advisor still delivers the smoke and rain advice its macro keeps for that case."""

from pathlib import Path

import pytest
import yaml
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
