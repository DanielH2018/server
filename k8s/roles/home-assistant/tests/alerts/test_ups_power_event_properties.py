"""What each change of the UPS's NUT flags sends to the phone, by scenario and over every pair.

Run: uv run pytest k8s/roles/home-assistant/tests/alerts/test_ups_power_event_properties.py
"""

import pytest
from home_sim import HomeSim
from hypothesis import given
from hypothesis import strategies as st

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


flags = st.builds(
    lambda power, extra: " ".join([power, *sorted(extra)]),
    st.sampled_from(["OL", "OB"]),
    st.sets(st.sampled_from(["LB", "RB", "CHRG", "DISCHRG"])),
)


def _critical(status: str) -> bool:
    return {"OB", "LB"} <= set(status.split())


@given(before=flags, after=flags)
def test_a_push_pierces_exactly_when_the_ups_becomes_low_and_on_battery(before, after):
    pierced = any(push.get("pierce") for push in pushes(before, after))
    assert pierced is (_critical(after) and not _critical(before))


@given(before=flags, after=flags.filter(lambda status: status.startswith("OL")))
def test_no_push_names_a_shutdown_while_mains_is_on(before, after):
    assert not any("shut" in push["message"] for push in pushes(before, after))
