import re

from hypothesis import given
from hypothesis import strategies as st

from lib import prom_duration

_ORACLE = re.compile(r"(\d+y)?(\d+w)?(\d+d)?(\d+h)?(\d+m)?(\d+s)?(\d+ms)?", re.ASCII)


def test_a_compound_duration_sums_its_components():
    assert prom_duration.seconds("1w2d3h4m5s") == 788645


def test_milliseconds_and_years_are_units():
    assert prom_duration.seconds("1y500ms") == 31536000.5


def test_a_unit_outside_the_callers_set_is_not_a_duration():
    assert prom_duration.seconds("90s", units=frozenset("mh")) is None


@given(st.text(alphabet="0123456789١ymwdhs ", max_size=12))
def test_seconds_rejects_exactly_what_the_strict_oracle_rejects(text):
    accepted = bool(text) and _ORACLE.fullmatch(text) is not None
    assert (prom_duration.seconds(text) is not None) == accepted
