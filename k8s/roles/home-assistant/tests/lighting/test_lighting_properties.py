"""Properties of the wake ramp, hand-set levels, the ambient fill and the bedtime prompt in custom_templates/lighting.jinja.

Run: uv run pytest k8s/roles/home-assistant/tests/lighting/test_lighting_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st
from jinja_harness import render_macro

LIGHT = "lighting.jinja"

ramp_minutes = st.floats(0, 45, allow_nan=False)


def is_true(rendered):
    return rendered == "True"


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


percent = st.floats(0, 100, allow_nan=False)
in_window = st.floats(0, 44.99, allow_nan=False)


@given(e=in_window, level=percent, shown=percent)
def test_only_a_level_below_the_ramp_and_the_lights_dims_the_wake(e, level, shown):
    dims = is_true(render_macro(LIGHT, "dims_the_wake", e, level, shown))
    last_frame = brightness(max(0, e - 1))
    if level >= brightness(e) or level >= shown > 0:
        assert not dims
    if level < last_frame and (level < shown or shown == 0):
        assert dims


@given(e=st.floats(0, 60, allow_nan=False), shown=percent, old_s=st.integers(1, 10**6))
def test_whatever_the_lights_show_only_a_stamp_of_this_wake_holds_a_frame(
    e, shown, old_s
):
    """A bulb whose reply was lost can show any level, and the ramp goes on."""
    now, before = NOON + e * 60, NOON - old_s
    assert is_true(
        render_macro(LIGHT, "wake_frame_due", e, before, before, now, shown)
    ) is (e < 45)
    assert not is_true(
        render_macro(LIGHT, "wake_frame_due", e, NOON + 1, before, now, shown)
    )


@given(e=in_window, set_at=in_window, shown=percent)
def test_a_hand_set_level_holds_until_the_ramp_reaches_it(e, set_at, shown):
    set_at = min(e, set_at)
    now, hand = NOON + e * 60, NOON + set_at * 60 + 0.001
    due = is_true(render_macro(LIGHT, "wake_frame_due", e, None, hand, now, shown))
    answered = now - hand > 10
    assert due is (answered and shown <= brightness(e) + 2)


@given(
    hour=st.integers(0, 23),
    level=st.integers(14, 255),
    changed_s=st.floats(0, 10**5, allow_nan=False),
    lux=st.floats(0, 2000, allow_nan=False),
)
def test_a_lit_room_gets_the_same_automatic_level_whatever_its_lamps_give(
    hour, level, changed_s, lux
):
    ambient = render_macro(LIGHT, "ambient_lux", True, level, changed_s, lux)
    dark = render_macro(LIGHT, "natural_brightness", hour, 0)
    assert render_macro(LIGHT, "natural_brightness", hour, ambient) == dark


@given(
    level=st.integers(0, 255),
    settled_s=st.floats(0, 10**5, allow_nan=False),
    lux=st.one_of(
        st.floats(0, 2000, allow_nan=False), st.sampled_from(["unknown", "unavailable"])
    ),
)
def test_lights_that_read_on_are_doubted_only_in_a_room_read_as_dark(
    level, settled_s, lux
):
    dark = not isinstance(lux, str) and lux < 1
    doubted = dark and level > 26 and settled_s > 180
    assert (
        is_true(render_macro(LIGHT, "lights_lit", True, level, settled_s, lux))
        is not doubted
    )
    assert not is_true(render_macro(LIGHT, "lights_lit", False, level, settled_s, lux))


@given(
    level=st.one_of(st.none(), st.integers(0, 255)),
    mode=st.sampled_from(["xy", "color_temp", None]),
    wake_h=st.floats(0, 72, allow_nan=False),
)
@example(level=8, mode="xy", wake_h=7.5)
def test_a_leftover_nightlight_is_dim_amber_and_older_than_any_wake_of_today(
    level, mode, wake_h
):
    left = is_true(
        render_macro(LIGHT, "nightlight_left_on", mode, level, wake_h * 3600)
    )
    assert left is (mode == "xy" and (level or 0) <= 13 and wake_h > 8)


@given(
    empty_from=st.integers(0, 95 * 60),
    offset_s=st.integers(0, 59),
    lit_from=st.integers(-3600, 95 * 60),
)
def test_an_empty_room_is_put_out_at_one_tick_a_wake_at_most(
    empty_from, offset_s, lit_from
):
    """Ticks run each minute, `offset_s` past the anchor's second. The room stays empty and lit."""
    due = []
    for now in range(offset_s, 95 * 60, 60):
        empty_s = now - empty_from if now >= empty_from else -1
        lit_s = now - lit_from if now >= lit_from else -1
        args = (now / 60, empty_s, lit_s)
        if is_true(render_macro(LIGHT, "wake_absence_due", *args)):
            due.append(now)
    first = next(
        now
        for now in range(offset_s, 10**5, 60)
        if now >= max(75 * 60, empty_from + 300)
    )
    lit_long_enough = first - lit_from >= 240
    assert due == ([first] if first < 90 * 60 and lit_long_enough else [])


near = st.one_of(st.none(), st.integers(-300, 300))


@given(
    wake_start=near,
    old=near,
    last_wake=st.one_of(st.none(), st.integers(-300, 0)),
    hour=st.integers(0, 23),
    cancelled=st.booleans(),
)
def test_the_fallback_ends_only_a_night_whose_wake_is_neither_near_nor_running(
    wake_start, old, last_wake, hour, cancelled
):
    """Every anchor is in minutes from now."""
    ws, old_ws, lw = (
        None if minutes is None else NOON + minutes * 60
        for minutes in (wake_start, old, last_wake)
    )
    name = "night_ends_without_a_wake"
    rendered = render_macro(LIGHT, name, ws, old_ws, lw, NOON, hour, cancelled)
    near_or_running = (last_wake is not None and last_wake > -45) or (
        wake_start is not None
        and -45 < wake_start <= 120
        # An alarm that rang inside the last ramp belongs to it.
        and not (
            wake_start < 0
            and last_wake is not None
            and 0 <= wake_start - last_wake < 45
        )
    )
    ends_here = not cancelled or (hour >= 9 and old is not None and 0 <= old <= 120)
    assert is_true(rendered) is (not near_or_running and ends_here)
