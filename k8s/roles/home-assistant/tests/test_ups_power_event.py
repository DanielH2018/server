"""What each change of the UPS's NUT flags sends to the phone."""

import pytest
from home_sim import HomeSim

STATUS = "sensor.apc_ups_status_data"


def pushes(before: str, after: str) -> list[dict]:
    """Every push that one change of the NUT flags sends."""
    home = HomeSim(
        {
            STATUS: before,
            "sensor.apc_ups_battery_charge": "8",
            "sensor.apc_ups_battery_runtime": "90",
        },
        automations=("ups_power_event",),
        sensors=(),
    )
    home.set(STATUS, after)
    return [*home.pushes(), *home.pushes(recovery=True)]


@pytest.mark.parametrize("before", ["OL", "OB DISCHRG", "OL CHRG LB"])
def test_a_low_battery_during_an_outage_is_critical(before):
    (push,) = pushes(before, "OB DISCHRG LB")
    assert push["pierce"] is True
    assert "may shut down" in push["message"]


def test_a_low_battery_with_mains_on_says_it_recharges():
    (push,) = pushes("OL", "OL CHRG LB")
    assert "pierce" not in push
    assert "recharging" in push["message"]
    assert "shut" not in push["message"]


def test_mains_returning_to_a_low_battery_reads_as_restored():
    (push,) = pushes("OB DISCHRG", "OL CHRG LB")
    assert push["recovery"] is True
