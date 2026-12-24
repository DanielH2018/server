"""bedroom_sensor_offline_alert and zigbee_bridge_offline hold their wait in a template sensor's
delay_on, which HA re-arms at every start, not in a trigger `for:`, which a restart cancels for good."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from jinja_harness import render_template

FILES = Path(__file__).resolve().parent.parent / "files"
WATCHED = {
    "sensor.bedroom_airgradient_one_carbon_dioxide",
    "binary_sensor.aqara_fp300_presence",
    "fan.tower_fan",
}
BRIDGE_DETECTOR = "binary_sensor.zigbee_bridge_offline"
BRIDGE = "binary_sensor.zigbee2mqtt_bridge_connection_state"


def _alert() -> dict:
    automations = yaml.safe_load((FILES / "automations" / "alerts.yaml").read_text())
    return next(a for a in automations if a.get("id") == "bedroom_sensor_offline_alert")


def _bridge_alert() -> dict:
    automations = yaml.safe_load((FILES / "automations" / "system.yaml").read_text())
    return next(a for a in automations if a.get("id") == "zigbee_bridge_offline")


def _triggers(alert: dict) -> dict[str, dict]:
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


def test_the_offline_trigger_holds_no_timer_and_fires_from_unknown():
    offline = _triggers(_alert())["offline"]
    assert "for" not in offline
    assert offline["to"] == "on"
    assert "from" not in offline


def test_recovery_fires_only_after_a_reported_outage():
    triggers = _triggers(_alert())
    assert (triggers["recovery"]["from"], triggers["recovery"]["to"]) == ("on", "off")
    assert triggers["recovery"]["entity_id"] == triggers["offline"]["entity_id"]


def test_every_watched_device_has_a_five_minute_detector():
    detectors = _detectors()
    entities = _triggers(_alert())["offline"]["entity_id"]
    assert all(e in detectors for e in entities)
    assert {_watched_entity(detectors[e]) for e in entities} == WATCHED
    assert {detectors[e]["delay_on"] for e in entities} == {"00:05:00"}


@pytest.mark.parametrize(
    ("source_state", "offline"),
    [("unavailable", True), ("unknown", False)],
)
def test_a_detector_is_on_only_while_its_device_is_unavailable(source_state, offline):
    detectors = _detectors()
    for entity in _triggers(_alert())["offline"]["entity_id"]:
        assert _is_on(detectors[entity], source_state) is offline


@pytest.mark.parametrize("minutes_on", [2, 30])
def test_every_recovery_edge_sends_a_recovery_push(minutes_on):
    recovery = next(s for s in _alert()["action"] if "choose" in s)["default"][0]
    turned_on = datetime(2026, 11, 29, 19, 33, tzinfo=UTC)
    trigger = SimpleNamespace(
        id="recovery",
        from_state=SimpleNamespace(state="on", last_changed=turned_on),
        to_state=SimpleNamespace(
            state="off", last_changed=turned_on + timedelta(minutes=minutes_on)
        ),
    )
    gate = recovery.get("if", "{{ true }}")
    rendered = render_template(
        gate, trigger=trigger, as_timestamp=lambda dt: dt.timestamp()
    )
    assert rendered == "True"
    notify = recovery["then"][0] if "if" in recovery else recovery
    assert notify["service"] == "script.bedroom_notify"
    assert notify["data"]["recovery"] is True


def test_the_bridge_trigger_is_the_detector_turning_on_with_no_timer():
    offline = _triggers(_bridge_alert())["offline"]
    assert offline["entity_id"] == BRIDGE_DETECTOR
    assert offline["to"] == "on"
    assert "for" not in offline
    assert "from" not in offline


def test_bridge_recovery_fires_only_on_the_detector_turning_off_from_on():
    recovery = _triggers(_bridge_alert())["recovery"]
    assert recovery["entity_id"] == BRIDGE_DETECTOR
    assert (recovery["from"], recovery["to"]) == ("on", "off")


def test_the_bridge_detector_holds_the_bridge_state_for_two_minutes():
    detector = _detectors()[BRIDGE_DETECTOR]
    assert _watched_entity(detector) == BRIDGE
    assert detector["delay_on"] == "00:02:00"


@pytest.mark.parametrize(
    ("bridge_state", "offline"),
    [("off", True), ("unavailable", True), ("unknown", True), ("on", False)],
)
def test_the_bridge_detector_is_on_whenever_the_bridge_is_not_connected(
    bridge_state, offline
):
    assert _is_on(_detectors()[BRIDGE_DETECTOR], bridge_state) is offline


def test_every_bridge_recovery_edge_sends_a_recovery_push():
    notify = next(s for s in _bridge_alert()["action"] if "choose" in s)["default"][0]
    assert notify["service"] == "script.bedroom_notify"
    assert notify["data"]["recovery"] is True
