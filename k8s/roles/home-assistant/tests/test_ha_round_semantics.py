"""Pin HA's banker's-rounding semantics so the Jinja harness can never silently drift from
Home Assistant's forgiving_round (which fan.jinja's .5-midpoint level math depends on), and
pin that a bare float, int or round raises on a non-number, and a bare bool on a non-boolean,
as HA's forgiving filters do."""

import pytest
from jinja_harness import (
    _forgiving_bool,
    _forgiving_float,
    _forgiving_int,
    _forgiving_round,
    render_template,
)


def test_half_rounds_to_even_not_away_from_zero():
    # Banker's rounding: ties go to the nearest EVEN integer.
    # fact: .claude/skills/ha-edit-automation/SKILL.md#2. If it's math, put it in a tested macro — don't inline
    assert _forgiving_round(0.5) == 0
    assert _forgiving_round(1.5) == 2
    assert _forgiving_round(2.5) == 2
    assert _forgiving_round(3.5) == 4


def test_returns_int_at_precision_zero():
    assert isinstance(_forgiving_round(1.4), int)
    assert _forgiving_round(1.4) == 1
    assert _forgiving_round(1.6) == 2


def test_bare_round_raises_on_a_non_number():
    with pytest.raises(ValueError, match="round got invalid input 'unavailable'"):
        _forgiving_round("unavailable")


def test_round_with_a_default_returns_it_on_a_non_number():
    assert _forgiving_round("unavailable", 0, default="?") == "?"


def test_bare_float_raises_on_a_non_number():
    with pytest.raises(ValueError, match="float got invalid input 'unavailable'"):
        _forgiving_float("unavailable")


def test_bare_int_raises_on_a_non_number():
    with pytest.raises(ValueError, match="int got invalid input 'unavailable'"):
        _forgiving_int("unavailable")


def test_a_bare_int_in_a_template_raises_on_an_unavailable_state():
    with pytest.raises(ValueError, match="int got invalid input 'unavailable'"):
        render_template("{{ state | int }}", state="unavailable")


def test_int_truncates_a_decimal_string_like_ha():
    assert _forgiving_int("42.7") == 42


@pytest.mark.parametrize("value", ["unavailable", "none", "", None])
def test_bare_bool_raises_on_a_non_boolean(value):
    with pytest.raises(ValueError, match="bool got invalid input"):
        _forgiving_bool(value)


@pytest.mark.parametrize(
    ("value", "expected"), [("on", True), (" OFF ", False), (2, True), (0.0, False)]
)
def test_bool_accepts_what_ha_cv_boolean_accepts(value, expected):
    assert _forgiving_bool(value) is expected
