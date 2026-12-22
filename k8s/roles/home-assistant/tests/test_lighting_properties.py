"""Properties of the wake ramp and the ambient-fill brightness in custom_templates/lighting.jinja.

Run: uv run pytest k8s/roles/home-assistant/tests/test_lighting_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st
from jinja_harness import render_macro

LIGHT = "lighting.jinja"

ramp_minutes = st.floats(0, 45, allow_nan=False)


def brightness(elapsed):
    return int(render_macro(LIGHT, "wake_brightness", elapsed))


@given(a=ramp_minutes, b=ramp_minutes)
def test_the_ramp_only_brightens_and_stays_in_range(a, b):
    early, late = sorted((a, b))
    assert 1 <= brightness(early) <= brightness(late) <= 100


@given(e=st.floats(0, 44.9, allow_nan=False))
def test_the_ramp_rises_at_most_one_percent_per_six_seconds(e):
    assert brightness(e + 0.1) - brightness(e) <= 1


@given(
    hour=st.integers(0, 23),
    lux=st.floats(0, 2000, allow_nan=False),
    more=st.floats(0, 2000, allow_nan=False),
)
def test_ambient_fill_dims_as_the_room_brightens_and_stays_visible(hour, lux, more):
    dim = int(render_macro(LIGHT, "natural_brightness", hour, lux))
    dimmer = int(render_macro(LIGHT, "natural_brightness", hour, lux + more))
    assert 5 <= dimmer <= dim <= 55


NOON = 1_800_000_000.0


@given(
    gap_min=st.integers(60, 24 * 60),
    offset_s=st.integers(0, 59),
    ran=st.sets(st.integers(0, 119), min_size=1),
)
def test_each_wake_is_released_at_the_first_tick_that_runs_and_never_again(
    gap_min, offset_s, ran
):
    """Two wakes `gap_min` apart, ticked once a minute with only the minutes in `ran` running."""
    released = 0.0
    for anchor in (NOON, NOON + (gap_min + 60) * 60):
        releases = []
        for minute in sorted(ran):
            now = anchor + minute * 60 + offset_s
            elapsed = (now - anchor) / 60
            if (
                render_macro(LIGHT, "wake_release_due", elapsed, released, now)
                == "True"
            ):
                releases.append(minute)
                released = float(int(now))
        eligible = [m for m in sorted(ran) if 45 <= m < 90]
        assert releases == eligible[:1]
