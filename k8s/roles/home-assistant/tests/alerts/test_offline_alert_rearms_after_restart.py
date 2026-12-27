"""bedroom_sensor_offline_alert and zigbee_bridge_offline alert once for an outage, across a restart.

Their wait is a template sensor's delay_on, which HA re-arms at every start. A restart cancels a
trigger's `for:` for good.
"""

from typing import NamedTuple

import pytest
from home_sim import STARTUP_SECONDS, HomeSim


class Device(NamedTuple):
    detector: str
    source: str
    healthy: str = "on"
    down: str = "unavailable"
    hold: int = 300


AIRGRADIENT = Device(
    "bedroom_airgradient", "sensor.bedroom_airgradient_one_carbon_dioxide", "600"
)
FP300 = Device("bedroom_fp300", "binary_sensor.aqara_fp300_presence")
FAN = Device("tower_fan", "fan.tower_fan")
BRIDGE = Device(
    "zigbee_bridge",
    "binary_sensor.zigbee2mqtt_bridge_connection_state",
    down="off",
    hold=120,
)


def _home(device: Device, state: str) -> HomeSim:
    return HomeSim(
        {device.source: state},
        automations=("bedroom_sensor_offline_alert", "zigbee_bridge_offline"),
        sensors=(f"binary_sensor.{device.detector}_offline",),
    )


def _while_running(device: Device) -> tuple[HomeSim, int]:
    home = _home(device, device.healthy)
    home.set(device.source, device.down)
    return home, device.hold


def _restarted_inside_the_hold(device: Device) -> tuple[HomeSim, int]:
    home, hold = _while_running(device)
    home.advance(hold - 10)
    home.restart()
    return home, hold - STARTUP_SECONDS


def _down_at_the_first_start(device: Device) -> tuple[HomeSim, int]:
    return _home(device, device.down), device.hold - STARTUP_SECONDS


@pytest.mark.parametrize(
    "device",
    [
        pytest.param(AIRGRADIENT, id="airgradient"),
        pytest.param(FP300, id="fp300"),
        pytest.param(FAN, id="fan"),
        pytest.param(BRIDGE, id="bridge"),
        pytest.param(BRIDGE._replace(down="unavailable"), id="mosquitto down"),
        pytest.param(BRIDGE._replace(down="unknown"), id="no bridge state"),
    ],
)
@pytest.mark.parametrize(
    "begin", [_while_running, _restarted_inside_the_hold, _down_at_the_first_start]
)
def test_an_outage_alerts_once_after_its_hold_and_recovers_once(begin, device):
    home, left = begin(device)
    home.advance(left - 1)
    assert home.calls == []
    home.advance(1)
    home.restart()
    home.advance(2 * device.hold)
    (alert,) = home.pushes()
    assert home.pushes(recovery=True) == []
    home.set(device.source, device.healthy)
    (recovery,) = home.pushes(recovery=True)
    assert recovery["tag"] == alert["tag"]
    assert len(home.pushes()) == 1


@pytest.mark.parametrize(
    "device", [AIRGRADIENT, FP300, FAN, BRIDGE], ids=lambda device: device.detector
)
def test_an_outage_shorter_than_its_hold_sends_nothing(device):
    home, hold = _while_running(device)
    home.advance(hold - 1)
    home.set(device.source, device.healthy)
    home.advance(2 * hold)
    assert home.calls == []


@pytest.mark.parametrize(
    "device", [AIRGRADIENT, FP300, FAN], ids=lambda device: device.detector
)
def test_a_device_with_no_state_yet_is_not_offline(device):
    home = _home(device, "unknown")
    home.advance(2 * device.hold)
    assert home.calls == []
