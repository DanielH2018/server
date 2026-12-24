"""`a_hand_set_level_is_kept` over generated light levels.

Run: uv run pytest k8s/roles/home-assistant/simulator/tests/test_bedroom_sim_hand_level_properties.py
"""

from _bedroom_journal import act, day, light, person
from bedroom.rules import judge
from hypothesis import given
from hypothesis import strategies as st

levels = st.integers(1, 100)


@given(
    button=st.sampled_from(["BEDROOM_START_BEDTIME", "BEDROOM_BOOST_FAN"]),
    before=levels,
    after=levels,
)
def test_a_notification_button_that_sets_no_level_makes_no_promise(
    button, before, after
):
    played = day(
        person("18:00", "room"),
        light("18:01", before),
        act("22:00", "tap", button),
        light("22:05", after),
    )
    assert judge(played, "a_hand_set_level_is_kept") == []
