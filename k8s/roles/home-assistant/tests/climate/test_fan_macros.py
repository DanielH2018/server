"""Unit tests for the DREO fan macros in custom_templates/fan.jinja."""

import math

from hypothesis import given
from hypothesis import strategies as st
from jinja_harness import _forgiving_round, render_macro

FAN = "fan.jinja"


def _level(pct):
    return int(render_macro(FAN, "pct_to_level", pct))


def _pct(level):
    return int(render_macro(FAN, "level_to_pct", level))


def _target(temp_f, cur_level, is_night, sleep, outdoor_temp_f: float = -999):
    return int(
        render_macro(
            FAN,
            "fan_target_level",
            temp_f,
            cur_level,
            is_night,
            sleep,
            outdoor_temp_f,
        )
    )


def test_send_pct_ceils_to_target_level():
    # The real fan.jinja promise: level_to_pct sends the MIDPOINT of a level's range, and the DREO
    # integration math.ceil()s the requested % up to a discrete level — landing exactly on L. (This
    # is NOT pct_to_level(level_to_pct(L)): pct_to_level expects the fan's REPORTED %, not the send %.)
    for level in range(1, 10):
        assert math.ceil(_pct(level) * 9 / 100) == level, (
            f"send% for L{level} does not ceil to it"
        )


def test_reported_pct_recovers_level():
    for level in range(1, 10):
        reported = _forgiving_round(level * 100 / 9)
        assert _level(reported) == level, f"reported% for L{level} does not recover it"


def test_off_below_start_temperature():
    assert _target(71.0, 0, False, False) == 0  # ideal 0 -> off
    assert _target(70.0, 3, False, False) == 0  # cold even with a fan already running


def test_curve_low_and_high_ends():
    assert _target(72.0, 0, False, False) == 1  # (72-71)/1.3 = 0.77 -> 1
    assert _target(83.0, 0, False, False) == 9  # (83-71)/1.3 = 9.23 -> 9


def test_hysteresis_steps_outside_deadband():
    # ideal 5.85 with cur_level 5 exceeds +0.7 -> step up.
    assert _target(78.6, 5, False, False) == 6


def test_night_cap_limits_to_level_4():
    assert _target(83.0, 0, True, False) == 4


# Outdoor temp picks the sleep-mode floor band (winter 2 / shoulder 3 / summer 4); the indoor curve
# modulates within [floor, 5].
def test_sleep_summer_floor_and_ceiling():
    # Summer (outdoor >= 68): floor L4, ceiling L5.
    assert (
        _target(83.0, 0, False, True, 80.0) == 5
    )  # hot room, curve ~9.2 -> L5 ceiling
    assert _target(74.0, 0, False, True, 80.0) == 4  # warm room, curve ~2.3 -> L4 floor


def test_sleep_floor_band_boundaries():
    # Bands are half-open at 45 and 68 °F. Cold room (curve wants 0) so the FLOOR is the output.
    assert _target(69.0, 0, False, True, 44.9) == 2  # just below 45 -> winter floor
    assert _target(69.0, 0, False, True, 45.0) == 3  # 45 -> shoulder floor
    assert _target(69.0, 0, False, True, 67.9) == 3  # just below 68 -> shoulder floor
    assert _target(69.0, 0, False, True, 68.0) == 4  # 68 -> summer floor


# fan_nudge_level: the Tap Dial fan step. Current level + delta, clamped to 0..9 (0 = off).
def _nudge(cur_level, delta):
    return int(render_macro(FAN, "fan_nudge_level", cur_level, delta))


def test_fan_nudge_steps_within_range():
    assert _nudge(3, 1) == 4
    assert _nudge(3, -1) == 2


def test_fan_nudge_stays_bounded_over_full_range():
    for cur in range(0, 10):
        for delta in (-1, 1):
            assert 0 <= _nudge(cur, delta) <= 9


@given(
    off_at=st.one_of(st.none(), st.integers(0, 10**10)),
    waited=st.integers(-(10**6), 10**6),
    slept=st.booleans(),
)
def test_an_off_ends_only_at_a_known_age_over_its_hold(off_at, waited, slept):
    hold = int(render_macro(FAN, "fan_off_hold_s", slept))
    held_until = None if off_at is None else off_at + hold
    now = (off_at or 0) + waited
    old = render_macro(FAN, "fan_off_is_old", held_until, now) == "True"
    assert old == (off_at is not None and waited > (120 if slept else 30) * 60)
