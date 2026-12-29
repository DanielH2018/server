"""`code_part` and `assigns`, the cluster-pins line reader, checked against PyYAML.

A line is drawn as `key: <scalar> [# comment]`, the scalar emitted by PyYAML in each of its
styles, so PyYAML says what the line holds. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/validate/tests/pins/test_cluster_pins_properties.py
"""

import re
from dataclasses import dataclass

import pytest
import yaml
from hypothesis import assume, example, given
from hypothesis import strategies as st
from lib import cluster_pin, yaml_fast
from lib.json_types import as_object

from validate import cluster_pins

KEYS = (*cluster_pin.PINS, cluster_pins.K3S_KEY, cluster_pins.K3S_ACK_KEY)
# What the reader's quote and comment states turn on, which `st.text()` alone rarely strings together.
TOKENS = ("#", " #", ";", "==", '"', "'", "''", "\\", '\\"', " ", "\t", ":", ": ")
# YAML counts neither as a space, so a `#` after one starts no comment.
WIDE_SPACES = ("\xa0", "\u3000")
values = st.text() | st.lists(
    st.sampled_from(TOKENS + WIDE_SPACES) | st.text(max_size=3), max_size=10
).map("".join)
# PyYAML refuses a non-printable character even in a comment, and a line break would end the line.
comment_text = st.text(
    st.characters(
        exclude_categories=("Cc", "Cs", "Cn"), exclude_characters="\u2028\u2029\ufeff"
    ),
    max_size=10,
)


@dataclass(frozen=True)
class Line:
    """One `key: <scalar>` line, with the value PyYAML emitted the scalar from."""

    key: str
    value: str
    text: str


@st.composite
def lines(draw, comments: st.SearchStrategy[str]) -> Line:
    key, value = draw(st.sampled_from(KEYS)), draw(values)
    scalar = yaml.safe_dump(
        value,
        default_style=draw(st.sampled_from([None, '"', "'"])),
        allow_unicode=draw(st.booleans()),
        width=float("inf"),
    )
    scalar = scalar.removesuffix("\n").removesuffix("\n...")
    # A plain or single-quoted dump of a value holding a line break spans several lines.
    assume(not set(scalar) & set("\r\n\x85\u2028\u2029"))
    comment = draw(st.none() | comments)
    tail = "" if comment is None else f" # {comment}"
    return Line(key, value, f"{key}: {scalar}{tail}")


@st.composite
def lines_beside_a_key(draw) -> tuple[Line, str]:
    """A line, and a key that its comment may quote."""
    other = draw(st.sampled_from(KEYS))
    quoting = comment_text.map(lambda text: f"{other}: {text}")
    return draw(lines(comment_text | quoting)), other


@given(lines_beside_a_key())
@example(
    (
        Line(
            "k3s_metallb_version",
            ':"',
            'k3s_metallb_version: :" # k3s_longhorn_version: ',
        ),
        "k3s_longhorn_version",
    )
)
def test_a_line_assigns_the_key_pyyaml_parses_and_not_one_its_comment_quotes(drawn):
    line, other = drawn
    assume(other != line.key)
    # A value that quotes `other:` reads as an assignment: the reader cuts comments only and
    # errs toward a refusal.
    assume(other not in line.value)
    # On a line inside a flow collection, a quote after one of these opens a scalar. One line does
    # not say whether it is inside one, so the reader keeps a plain scalar's comment.
    scalar = line.text.removeprefix(f"{line.key}: ")
    assume(scalar[0] in "\"'" or not re.search(r"[,\[{].*[\"']", line.value))

    assert set(as_object(yaml_fast.safe_load(line.text), "line")) == {line.key}
    assert cluster_pins.assigns(line.key, line.text)
    assert not cluster_pins.assigns(other, line.text)


@given(st.lists(values, min_size=1, max_size=3), st.sampled_from(KEYS))
@example(['x "y', '"z #w"'], "k3s_version")
@example(["x 'y", "'z #w'"], "k3s_version")
def test_a_flow_mapping_assigns_a_key_after_scalars_that_hold_quotes(scalars, key):
    flow = {f"k{n}": value for n, value in enumerate(scalars)} | {key: "v1"}
    text = yaml.safe_dump(
        flow, default_flow_style=True, sort_keys=False, width=float("inf")
    ).removesuffix("\n")
    assume(not set(text) & set("\r\n\x85  "))

    assert yaml_fast.safe_load(text) == flow
    assert cluster_pins.assigns(key, text)


@pytest.mark.parametrize(
    "text",
    [
        '{a: x "y, b: "z #w", k3s_version: v1}',
        "{a: x 'y, b: 'z #w', k3s_version: v1}",
        '{a: !!str "z #w", k3s_version: v1}',
        '{a: &x "z #w", k3s_version: v1}',
        '[!!str "z #w", {k3s_version: v1}]',
        '{? "z #w", k3s_version: v1}',
        '{a: x !y "y, b: "z #w", k3s_version: v1}',
        '{a: x &y "y, b: !!str "z #w", k3s_version: v1}',
        '{a: !!str &x "z #w", k3s_version: v1}',
        '{"a":"z #w", k3s_version: v1}',
        "{'a' :'z #w', k3s_version: v1}",
    ],
)
def test_a_flow_line_assigns_a_key_after_a_quoted_value_holding_a_hash(text):
    assert yaml_fast.safe_load(text)
    assert cluster_pins.assigns("k3s_version", text)
