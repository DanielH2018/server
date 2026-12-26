"""The battery and watch sources each have a threshold sensor (#8386, #8382).

`threshold_pairing_errors` (scripts/home_assistant/ha_state_checks.py) proves a declared threshold
is wired into the alert engine; it cannot tell a source was never declared.

The dashboard's CO2 gauge changes colour at the CO2 thresholds. Its literals are compared with
thresholds.yaml, not pinned, so a deliberate retune of both passes.
"""

import yaml
from home_sim import FILES, thresholds


def test_battery_and_watch_sources_have_threshold_sensors():
    sources = {
        s["entity_id"] for s in yaml.safe_load((FILES / "thresholds.yaml").read_text())
    }
    assert {
        "sensor.aqara_fp300_battery",
        "sensor.aqara_t1_battery",
        "sensor.window_sensor_battery",
        "sensor.pixel_watch_next_alarm_overdue",
    } <= sources


CO2 = "sensor.bedroom_airgradient_one_carbon_dioxide"


def _gauges(card):
    if isinstance(card, dict):
        if card.get("type") == "gauge":
            yield card
        card = list(card.values())
    if isinstance(card, list):
        for child in card:
            yield from _gauges(child)


def test_the_gauge_turns_yellow_at_co2_high_and_red_at_co2_severe():
    dashboard = yaml.safe_load((FILES / "ui-lovelace.yaml").read_text())
    (gauge,) = [g for g in _gauges(dashboard) if g["entity"] == CO2]
    tiers = thresholds()
    assert (
        gauge["severity"]["yellow"] == tiers["binary_sensor.bedroom_co2_high"]["upper"]
    )
    assert (
        gauge["severity"]["red"] == tiers["binary_sensor.bedroom_co2_severe"]["upper"]
    )
