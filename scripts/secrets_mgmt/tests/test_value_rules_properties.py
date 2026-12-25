"""`value_rules`'s placement and URL rules over generated values, in the shapes the render uses.

The shapes are the ones measured with the pinned `flux build`: a placeholder that is a plain
field's whole value, one inside a longer plain scalar, one inside a scalar the serialiser
single-quotes, and one inside a multi-line config file, which Flux writes as a block scalar.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_value_rules_properties.py
"""

import string

from hypothesis import given
from hypothesis import strategies as st

from lib import plain_scalar
from secrets_mgmt.cluster_use import Placement
from secrets_mgmt.value_rules import (
    QUERY_RESERVED,
    URL_RESERVED,
    placement_problems,
    url_problems,
    url_reserved,
)

KEY = "probe_key"
PLAIN = {
    "inside-text": "requirepass ${probe_key}",
    "url": "redis://:${probe_key}@redis:6379/0",
    "beside-another-key": "${other_key} ${probe_key}",
}
SHAPES = {
    **PLAIN,
    "whole": "${probe_key}",
    "single-quoted": '{"pw": "${probe_key}"}',
    "config-file": "server:\n  hmac_secret: '${probe_key}'\n  network_key: ${probe_key}\n",
}


def _placed(field: str) -> Placement:
    document = {"apiVersion": "v1", "kind": "ConfigMap", "data": {"v": field}}
    return Placement("probe ConfigMap/probe", document, frozenset({KEY}))


SAFE = st.text(string.ascii_letters + string.digits + "._~+=/@%#-", max_size=40).map(
    lambda tail: "v" + tail
)
ASCII = st.text(
    st.characters(min_codepoint=0x20, max_codepoint=0x7E, exclude_characters="\"\\'"),
    max_size=20,
)
LINE = st.text(
    st.characters(exclude_categories=("Cc", "Cs", "Cn", "Zl", "Zp")), max_size=40
)


@given(value=SAFE, shape=st.sampled_from(sorted(SHAPES)))
def test_a_value_of_safe_characters_is_never_refused(value, shape):
    assert placement_problems(KEY, value, _placed(SHAPES[shape])) == []


@given(
    prefix=ASCII,
    run=st.sampled_from([" #", ": "]),
    suffix=ASCII,
    shape=st.sampled_from(sorted(PLAIN)),
)
def test_a_space_hash_or_colon_space_inside_a_plain_scalar_is_always_refused(
    prefix, run, suffix, shape
):
    value = prefix + run + suffix
    assert len(placement_problems(KEY, value, _placed(PLAIN[shape]))) == 1


@given(
    value=st.from_regex(
        r"[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}( [0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2})?",
        fullmatch=True,
    )
)
def test_a_date_shaped_whole_field_value_never_raises_and_is_refused_if_retyped(value):
    """`2001-13-40` raised from PyYAML's constructor; it is refused like any retyped value.

    A shape PyYAML keeps as a string, such as `0000-0-0`, is left to `plain_scalar.refused`.
    """
    problems = placement_problems(KEY, value, _placed(SHAPES["whole"]))
    assert bool(problems) != plain_scalar.yaml_1_1_keeps(value)


@given(value=LINE)
def test_any_one_line_value_inside_a_config_file_is_never_refused(value):
    assert placement_problems(KEY, value, _placed(SHAPES["config-file"])) == []


URL_SHAPES = {
    "userinfo": "redis://:${probe_key}@redis:6379/0",
    "host": "https://${probe_key}.r2.cloudflarestorage.com",
    "path": "https://hc-ping.com/${probe_key}/etcd-snapshot-offbox",
    "query": '{"url": "https://maps.example/v5/map?size=5&key=${probe_key}"}',
}
NOT_URL_SHAPES = {
    **{name: field for name, field in SHAPES.items() if name != "url"},
    "after-a-url": "remote https://example.com ${probe_key}",
    "after-a-quoted-url": "'https://example.com' '${probe_key}'",
    "no-slashes": "mailto:${probe_key}",
}
URL_SAFE = st.text(
    st.characters(
        exclude_categories=("Cs",), exclude_characters=URL_RESERVED + QUERY_RESERVED
    ),
    min_size=1,
    max_size=30,
)
URL_RUN = st.text(
    st.characters(min_codepoint=0x21, max_codepoint=0x7E, exclude_characters="\"'<>$"),
    max_size=20,
)
BEFORE_QUERY = st.text(
    st.characters(min_codepoint=0x21, max_codepoint=0x7E, exclude_characters="\"'<>$?"),
    max_size=20,
)


@given(
    scheme=st.from_regex(r"[A-Za-z][A-Za-z0-9+.-]{0,8}", fullmatch=True),
    run=URL_RUN,
    gap=st.sampled_from([" ", "\n", "\t", '"', "'", "<", ">"]),
)
def test_a_reference_is_inside_a_url_until_whitespace_or_a_quote_ends_the_url(
    scheme, run, gap
):
    assert url_reserved(KEY, {"v": f"{scheme}://{run}${{{KEY}}}"})
    assert not url_reserved(KEY, {"v": f"{scheme}://{run}{gap}${{{KEY}}}"})


@given(value=URL_SAFE, shape=st.sampled_from(sorted(URL_SHAPES)))
def test_a_value_free_of_url_reserved_characters_passes_inside_a_url(value, shape):
    assert url_problems(KEY, value, _placed(URL_SHAPES[shape])) == []


@given(
    head=URL_SAFE,
    char=st.sampled_from(URL_RESERVED),
    tail=URL_SAFE,
    shape=st.sampled_from(sorted(URL_SHAPES)),
)
def test_a_url_reserved_character_inside_a_url_is_always_refused(
    head, char, tail, shape
):
    assert url_problems(KEY, head + char + tail, _placed(URL_SHAPES[shape]))


@given(
    before=BEFORE_QUERY,
    after=URL_RUN,
    head=URL_SAFE,
    char=st.sampled_from(QUERY_RESERVED),
    tail=URL_SAFE,
)
def test_a_query_reserved_character_is_refused_only_after_the_question_mark(
    before, after, head, char, tail
):
    value = head + char + tail
    assert url_problems(KEY, value, _placed(f"https://{before}?{after}${{{KEY}}}"))
    path = f"https://{before}${{{KEY}}}{after}"
    assert url_problems(KEY, value, _placed(path)) == []


@given(value=st.text(), shape=st.sampled_from(sorted(NOT_URL_SHAPES)))
def test_any_value_placed_outside_a_url_passes_the_url_check(value, shape):
    assert url_problems(KEY, value, _placed(NOT_URL_SHAPES[shape])) == []
