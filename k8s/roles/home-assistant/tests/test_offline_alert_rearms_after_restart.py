"""bedroom_sensor_offline_alert holds its 5 min in a template sensor's delay_on, which HA re-arms
at every start, not in a trigger `for:`, which a restart cancels for good."""

import re
from pathlib import Path

import pytest
import yaml
from jinja_harness import render_template

FILES = Path(__file__).resolve().parent.parent / "files"
WATCHED = {
    "sensor.bedroom_airgradient_one_carbon_dioxide",
    "binary_sensor.aqara_fp300_presence",
    "fan.tower_fan",
}


def _triggers() -> dict[str, dict]:
    automations = yaml.safe_load((FILES / "automations" / "alerts.yaml").read_text())
    alert = next(
        a for a in automations if a.get("id") == "bedroom_sensor_offline_alert"
    )
    return {t["id"]: t for t in alert["trigger"]}


def _detectors() -> dict[str, dict]:
    blocks = yaml.safe_load((FILES / "templates.yaml").read_text())
    sensors = [s for block in blocks for s in block.get("binary_sensor", [])]
    return {
        "binary_sensor." + re.sub(r"[^a-z0-9]+", "_", s["name"].lower()).strip("_"): s
        for s in sensors
    }


def _watched_entity(detector: dict) -> str:
    match = re.search(r"states\('([^']+)'\)", detector["state"])
    assert match, detector["state"]
    return match.group(1)


def _is_on(detector: dict, source_state: str) -> bool:
    rendered = render_template(detector["state"], states=lambda _entity: source_state)
    return rendered == "True"


def test_the_offline_trigger_has_no_for_that_a_restart_cancels():
    assert "for" not in _triggers()["offline"]


def test_the_offline_trigger_fires_from_unknown_as_well_as_off():
    offline = _triggers()["offline"]
    assert offline["to"] == "on"
    assert "from" not in offline


def test_recovery_fires_only_after_a_reported_outage():
    triggers = _triggers()
    assert (triggers["recovery"]["from"], triggers["recovery"]["to"]) == ("on", "off")
    assert triggers["recovery"]["entity_id"] == triggers["offline"]["entity_id"]


def test_every_watched_device_has_a_five_minute_detector():
    detectors = _detectors()
    entities = _triggers()["offline"]["entity_id"]
    assert all(e in detectors for e in entities)
    assert {_watched_entity(detectors[e]) for e in entities} == WATCHED
    assert {detectors[e]["delay_on"] for e in entities} == {"00:05:00"}


@pytest.mark.parametrize(
    ("source_state", "offline"),
    [("unavailable", True), ("unknown", False), ("on", False), ("412", False)],
)
def test_a_detector_is_on_only_while_its_device_is_unavailable(source_state, offline):
    detectors = _detectors()
    for entity in _triggers()["offline"]["entity_id"]:
        assert _is_on(detectors[entity], source_state) is offline
