"""The bedroom air quality tile reads both sensors from Prometheus.

Prometheus scrapes Home Assistant, so the start page needs no Home Assistant login.

Run: uv run pytest tests/services/homepage/test_homepage_air_quality_tile.py
"""

from _homepage_config import tiles


def test_the_air_quality_tile_queries_prometheus_for_both_bedroom_sensors():
    widget = dict(tiles())["Home Assistant"]["widget"]

    assert widget["type"] == "prometheusmetric"
    assert widget["url"].startswith("http://prometheus.")
    assert [metric["query"] for metric in widget["metrics"]] == [
        'hass_sensor_carbon_dioxide_ppm{entity="sensor.bedroom_airgradient_one_carbon_dioxide"}',
        'hass_sensor_state{entity="sensor.bedroom_airgradient_one_voc_index"}',
    ]
