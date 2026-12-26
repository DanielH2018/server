"""The standalone-value guard's resolver (target slice R2, PR 1c).

The values and their outcomes were measured against the pinned flux CLI v2.9.6; CI's flux
probe re-measures the corpus on every run.

Run: uv run pytest scripts/lib/tests/utils/test_plain_scalar.py
"""

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib.yaml_fast import safe_load
from lib.plain_scalar import go_yaml_v2_types, refused, yaml_1_1_keeps

_ANY_TEXT = st.text(alphabet=st.characters(blacklist_categories=["Cs"]), max_size=20)
_YAML_INDICATORS = st.text(
    alphabet="#&!*{}[]:,-?|>'\"%@0123456789._exob \u2028\u2029\x85\t", max_size=20
)
_VALUES = st.one_of(_ANY_TEXT, _YAML_INDICATORS)


@pytest.mark.parametrize(
    "text", ["0123", "true", "yes", "1e3", "null", "", "1:20", "2001-12-14"]
)
def test_a_value_flux_would_retype_is_flagged(text):
    assert refused(text)


@pytest.mark.parametrize("text", ["abc", "a.b-c.example", "0123a"])
def test_a_value_flux_keeps_as_the_same_string_is_clean(text):
    assert not refused(text)


@pytest.mark.parametrize(
    "text",
    # PyYAML reads each as a string; the pinned CLI returned 1000, 8, 15, 1000 and true for the
    # first five. The last three each reach one more branch of the port: a dot, a sign, a date.
    ["1e3", "08", "0o17", "1.e3", "y", ".5e3", "-1e3", "2001-1-1"],
)
def test_the_go_yaml_port_types_what_yaml_1_1_reads_as_a_string(text):
    assert yaml_1_1_keeps(text)
    assert go_yaml_v2_types(text)


@example("0b_")  # PyYAML raises ValueError, not YAMLError
@example("0,")
@example("0}")
@example("0[")
@example("0?")
@example(":0")
@example("0\t0")
@example("a\u2028b")
@example("a\u2029b")
@example("a\x85b")
@example("0]>0")
@given(_VALUES)
def test_a_value_refused_passes_survives_every_field_position(text):
    if refused(text):
        return
    assert safe_load(f"k: {text}") == {"k": text}
    assert safe_load(f"- {text}") == [text]
    assert safe_load(f"{{k: {text}}}") == {"k": text}
