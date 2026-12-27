"""The battery and watch sources each have a threshold sensor (#8386, #8382).

`threshold_pairing_errors` (scripts/home_assistant/ha_state_checks.py) proves a declared threshold
is wired into the alert engine; it cannot tell a source was never declared.

The dashboard's CO2 gauge changes colour at the CO2 thresholds. Its literals are compared with
thresholds.yaml, not pinned, so a deliberate retune of both passes. The dashboard reads the T1's
illuminance, because the lights dominate the FP300's (#8388).
"""

from home_sim import FILES, load_yaml, thresholds


def test_battery_and_watch_sources_have_threshold_sensors():
    sources = {row["entity_id"] for row in thresholds().values()}
    assert {
        "sensor.aqara_fp300_battery",
        "sensor.aqara_t1_battery",
        "sensor.window_sensor_battery",
        "sensor.pixel_watch_next_alarm_overdue",
    } <= sources


CO2 = "sensor.bedroom_airgradient_one_carbon_dioxide"


def _cards(node):
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from _cards(child)


CARDS = list(_cards(load_yaml(FILES / "ui-lovelace.yaml")))


def test_the_gauge_turns_yellow_at_co2_high_and_red_at_co2_severe():
    (gauge,) = [c for c in CARDS if c.get("type") == "gauge" and c["entity"] == CO2]
    tiers = thresholds()
    assert (
        gauge["severity"]["yellow"] == tiers["binary_sensor.bedroom_co2_high"]["upper"]
    )
    assert (
        gauge["severity"]["red"] == tiers["binary_sensor.bedroom_co2_severe"]["upper"]
    )


def test_the_dashboard_shows_the_illuminance_that_the_lights_do_not_dominate():
    shown = {c["entity"] for c in CARDS if isinstance(c.get("entity"), str)}
    assert "sensor.aqara_t1_illuminance" in shown
    assert "sensor.aqara_fp300_illuminance" not in shown
