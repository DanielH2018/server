"""`threshold_held` over generated readings, with source dropouts and HA restarts between them.

Run: uv run pytest k8s/roles/home-assistant/tests/alerts/test_threshold_held_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from home_sim import ThresholdSensor
from jinja_harness import render_macro

RESTART = "restart"
UPPER = {"name": "x", "entity_id": "sensor.x", "upper": 60, "hysteresis": 3}
LOWER = {"name": "x", "entity_id": "sensor.x", "lower": 60, "hysteresis": 3}

readings = st.integers(50, 70).map(str)
interruptions = st.sampled_from(["unknown", "unavailable", RESTART])


def _held_after(config: dict, events: list[str]) -> list[bool]:
    """The held state after each reading; an interruption adds nothing to the list."""
    sensor, held, history = ThresholdSensor(config), False, []
    for event in events:
        if event == RESTART:
            sensor = ThresholdSensor(config)
            continue
        state, read = sensor.read(event)
        bounds = (read["upper"], read["lower"], read["hysteresis"])
        result = render_macro(
            "diagnostics.jinja",
            "threshold_held",
            state == "on",
            read["sensor_value"],
            *bounds,
            held,
        )
        if read["sensor_value"] is None:
            assert (result == "True") is held
        else:
            held = result == "True"
            history.append(held)
    return history


@given(
    config=st.sampled_from([UPPER, LOWER]),
    events=st.lists(st.one_of(readings, interruptions), max_size=20),
)
def test_interruptions_never_change_what_the_readings_decide(config, events):
    uninterrupted = [e for e in events if e.isdigit()]
    assert _held_after(config, events) == _held_after(config, uninterrupted)
