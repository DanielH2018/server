"""Properties of the wake ramp, the ambient fill and the bedtime prompt in custom_templates/lighting.jinja.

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
    alarm_min=st.integers(0, 24 * 60),
    now_s=st.integers(0, 24 * 60 * 60),
)
def test_an_alarm_moves_the_anchor_only_once_it_rings_after_the_ramp(alarm_min, now_s):
    """A wake stamped at NOON, with the watch's alarm `alarm_min` later."""
    alarm, now = NOON + alarm_min * 60, NOON + now_s
    anchor = alarm if alarm_min >= 45 and alarm <= now else NOON
    elapsed = float(render_macro(LIGHT, "wake_elapsed", alarm, NOON, now))
    assert elapsed == (now - anchor) / 60


tick = st.tuples(st.booleans(), st.booleans())


@given(
    gap_min=st.integers(60, 24 * 60),
    offset_s=st.integers(0, 59),
    ran=st.dictionaries(st.integers(0, 119), tick, min_size=1),
)
def test_each_wake_is_released_at_the_first_tick_that_may_and_never_again(
    gap_min, offset_s, ran
):
    """Two wakes `gap_min` apart. `ran` maps each minute that ticks to (may_light, lights_off)."""
    released = 0.0
    for anchor in (NOON, NOON + (gap_min + 60) * 60):
        releases = []
        for minute, gates in sorted(ran.items()):
            now = anchor + minute * 60 + offset_s
            args = ((now - anchor) / 60, released, now, *gates)
            if render_macro(LIGHT, "wake_release_due", *args) == "True":
                releases.append(minute)
                released = float(int(now))
        eligible = [m for m in sorted(ran) if 45 <= m < 90 and any(ran[m])]
        assert releases == eligible[:1]


@given(
    nights_ahead=st.integers(0, 14),
    alarm_min=st.integers(3 * 60, 11 * 60 - 1),
    late_s=st.integers(0, 59),
)
def test_the_fallback_prompt_is_quiet_only_before_tonights_winddown(
    nights_ahead, alarm_min, late_s
):
    """The 20:00 trigger runs `late_s` late. The alarm rings `alarm_min` past midnight."""
    eight_pm = NOON
    winddown = eight_pm + (4 * 60 + alarm_min - 9 * 60) * 60 + nights_ahead * 86400
    now = eight_pm + late_s
    due = render_macro(LIGHT, "fallback_prompt_due", winddown, now) == "True"
    assert due is (nights_ahead > 0 or winddown < now)
