"""zigbee_bridge_offline holds its 2 min in a template sensor's delay_on, which HA re-arms at
every start, not in a trigger `for:`, which a restart cancels for good."""

from pathlib import Path

import pytest
import yaml
from jinja_harness import render_template

FILES = Path(__file__).resolve().parent.parent / "files"
DETECTOR = "binary_sensor.zigbee_bridge_offline"
BRIDGE = "binary_sensor.zigbee2mqtt_bridge_connection_state"


def _alert() -> dict:
    automations = yaml.safe_load((FILES / "automations" / "system.yaml").read_text())
    return next(a for a in automations if a.get("id") == "zigbee_bridge_offline")


def _triggers() -> dict[str, dict]:
    return {t["id"]: t for t in _alert()["trigger"]}


def _detector() -> dict:
    blocks = yaml.safe_load((FILES / "templates.yaml").read_text())
    sensors = [s for block in blocks for s in block.get("binary_sensor", [])]
    return next(s for s in sensors if s["unique_id"] == "zigbee_bridge_offline")


def test_the_offline_trigger_is_the_detector_turning_on_with_no_timer():
    offline = _triggers()["offline"]
    assert offline["entity_id"] == DETECTOR
    assert offline["to"] == "on"
    assert "for" not in offline
    assert "from" not in offline


def test_recovery_fires_only_on_the_detector_turning_off_from_on():
    recovery = _triggers()["recovery"]
    assert recovery["entity_id"] == DETECTOR
    assert (recovery["from"], recovery["to"]) == ("on", "off")


def test_the_detector_holds_the_bridge_state_for_two_minutes():
    detector = _detector()
    assert f"states('{BRIDGE}')" in detector["state"]
    assert detector["delay_on"] == "00:02:00"


@pytest.mark.parametrize(
    ("bridge_state", "offline"),
    [("off", True), ("unavailable", True), ("unknown", True), ("on", False)],
)
def test_the_detector_is_on_whenever_the_bridge_is_not_connected(bridge_state, offline):
    rendered = render_template(
        _detector()["state"], states=lambda _entity: bridge_state
    )
    assert (rendered == "True") is offline


def test_every_recovery_edge_sends_a_recovery_push():
    notify = next(s for s in _alert()["action"] if "choose" in s)["default"][0]
    assert notify["service"] == "script.bedroom_notify"
    assert notify["data"]["recovery"] is True
