"""The harness's float and int filters over generated non-numeric input, against HA's contract:
a bare call raises ValueError, and a call with `default=` returns that default."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from jinja_harness import _forgiving_float, _forgiving_int


def _not_a_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return True
    return False


non_numeric = st.one_of(
    st.sampled_from(["unavailable", "unknown", "none", ""]),
    st.text().filter(_not_a_number),
)


@given(non_numeric)
def test_bare_float_raises_on_any_non_number(value):
    with pytest.raises(ValueError, match="float got invalid input"):
        _forgiving_float(value)


@given(non_numeric)
def test_bare_int_raises_on_any_non_number(value):
    with pytest.raises(ValueError, match="int got invalid input"):
        _forgiving_int(value)


@given(non_numeric, st.integers())
def test_float_and_int_return_the_given_default_on_any_non_number(value, default):
    assert _forgiving_float(value, default) == default
    assert _forgiving_int(value, default) == default
