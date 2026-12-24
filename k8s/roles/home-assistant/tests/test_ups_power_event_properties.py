"""`ups_power_event` over every pair of NUT flag sets.

Run: uv run pytest k8s/roles/home-assistant/tests/test_ups_power_event_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from test_ups_power_event import pushes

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
