"""`cluster_vars.placement_problems` over generated values, in the shapes the render places keys in.

The shapes are the ones measured with the pinned `flux build`: a placeholder that is a plain
field's whole value, one inside a longer plain scalar, one inside a scalar the serialiser
single-quotes, and one inside a multi-line config file, which Flux writes as a block scalar.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/secrets_mgmt/tests/test_cluster_vars_properties.py
"""

import string
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib import plain_scalar, yaml_fast
from secrets_mgmt.cluster_vars import (
    QUERY_RESERVED,
    URL_RESERVED,
    placement_problems,
    url_problems,
    url_reserved,
)
from secrets_mgmt.cluster_vars_check import Expected, Placement

KEY = "probe_key"
PLAIN = {
    "inside-text": "requirepass ${probe_key}",
    "url": "redis://:${probe_key}@redis:6379/0",
}
SHAPES = {
    **PLAIN,
    "whole": "${probe_key}",
    "single-quoted": '{"pw": "${probe_key}"}',
    "config-file": "server:\n  hmac_secret: '${probe_key}'\n  network_key: ${probe_key}\n",
}


def _expected(field: str) -> Expected:
    document = {"apiVersion": "v1", "kind": "ConfigMap", "data": {"v": field}}
    return Expected(
        frozenset({KEY}),
        frozenset(),
        (),
        (Placement("probe ConfigMap/probe", document, frozenset({KEY})),),
    )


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
    assert placement_problems({KEY: value}, _expected(SHAPES[shape])) == []


@given(
    prefix=ASCII,
    run=st.sampled_from([" #", ": "]),
    suffix=ASCII,
    shape=st.sampled_from(sorted(PLAIN)),
)
def test_a_space_hash_or_colon_space_inside_a_plain_scalar_is_always_refused(
    prefix, run, suffix, shape
):
    problems = placement_problems({KEY: prefix + run + suffix}, _expected(PLAIN[shape]))
    assert [key for key, _ in problems] == [KEY]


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
    problems = placement_problems({KEY: value}, _expected(SHAPES["whole"]))
    refused = [] if plain_scalar.yaml_1_1_keeps(value) else [KEY]
    assert [key for key, _ in problems] == refused


@given(value=LINE)
def test_any_one_line_value_inside_a_config_file_is_never_refused(value):
    assert placement_problems({KEY: value}, _expected(SHAPES["config-file"])) == []


def _keys(field: str, names: tuple[str, ...] = ("a", "b", "c", "d")) -> Expected:
    document = {"apiVersion": "v1", "kind": "ConfigMap", "data": {"v": field}}
    keys = frozenset(names)
    return Expected(
        keys, frozenset(), (), (Placement("probe ConfigMap/probe", document, keys),)
    )


@given(
    prefix=ASCII,
    suffix=ASCII,
    sound=SAFE,
    field=st.sampled_from(["${a} ${b}", "${b} ${a}", "redis://${b}:${a}@redis"]),
)
def test_a_sound_value_sharing_a_field_with_a_breaking_one_is_never_refused(
    prefix, suffix, sound, field
):
    problems = placement_problems(
        {"a": prefix + " #" + suffix, "b": sound}, _keys(field)
    )
    assert [key for key, _ in problems] == ["a"]


@given(sound=SAFE, head=SAFE, tail=SAFE)
def test_a_sound_value_beside_a_run_two_others_form_is_never_refused(sound, head, tail):
    problems = placement_problems(
        {"a": sound, "b": head + " ", "c": "#" + tail}, _keys("${a} ${b}${c}")
    )
    assert [key for key, _ in problems] == ["b", "c"]


@given(sound=SAFE, head=SAFE, tail=SAFE)
def test_a_sound_value_beside_a_run_three_others_form_is_never_refused(
    sound, head, tail
):
    problems = placement_problems(
        {"a": head + " ", "b": "", "c": "#" + tail, "d": sound},
        _keys("v ${a}${b}${c} ${d}"),
    )
    assert [key for key, _ in problems] == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("field", "values", "named"),
    [
        ("v ${a}${b}", {"a": "x ", "b": "#y"}, ["a", "b"]),
        ("${a} ${b}${c}", {"a": "p #q", "b": "x ", "c": "#y"}, ["a", "b", "c"]),
        ("v ${b}${c} ${a}", {"a": "ok", "b": "x:", "c": " y"}, ["b", "c"]),
        (
            "v ${a}${b} ${a}${c}${d}",
            {"a": "x ", "b": "#y", "c": "", "d": "#z"},
            ["a", "b", "c", "d"],
        ),
    ],
    ids=[
        "a-run-alone",
        "a-run-beside-a-broken-value",
        "a-failed-build-beside-a-sound-value",
        "a-run-of-three-sharing-a-key-with-a-run-of-two",
    ],
)
def test_a_run_two_values_form_names_both(field, values, named):
    problems = placement_problems(values, _keys(field))
    assert [key for key, _ in problems] == named


@given(broken=SAFE, rest=SAFE, head=SAFE, tail=SAFE, sound=SAFE)
def test_a_value_that_fails_the_build_alone_does_not_hide_a_pair_that_fails_it_together(
    broken, rest, head, tail, sound
):
    values = {"a": broken + ": " + rest, "b": head + ":", "c": " " + tail, "d": sound}
    problems = placement_problems(values, _keys("${a} ${b}${c} ${d}"))
    assert problems == [
        (key, f"{key}: Flux's build of probe ConfigMap/probe fails on it")
        for key in ("a", "b", "c")
    ]


def _counted_parses(limit: int) -> mock.Mock:
    """A `safe_load` that raises on its call past `limit`, so a search past the bound stops."""
    real = yaml_fast.safe_load

    def load(text):
        if load_mock.call_count > limit:
            raise AssertionError(f"more than {limit} parses")
        return real(text)

    load_mock = mock.Mock(side_effect=load)
    return load_mock


@given(
    sound=st.lists(SAFE, min_size=20, max_size=20),
    size=st.integers(min_value=2, max_value=20),
    at=st.integers(min_value=0, max_value=19),
    head=SAFE,
    tail=SAFE,
)
@example(sound=["v"] * 20, size=20, at=7, head="p", tail="q")
def test_one_breaking_value_in_a_field_is_judged_in_about_one_parse_per_key(
    sound, size, at, head, tail
):
    names = tuple(f"k{i}" for i in range(size))
    values = dict(zip(names, sound, strict=False))
    breaker = names[at % size]
    values[breaker] = head + " #" + tail
    field = " ".join(f"${{{name}}}" for name in names)
    parses = _counted_parses(limit=size + 2)
    with mock.patch.object(yaml_fast, "safe_load", parses):
        problems = placement_problems(values, _keys(field, names))
    assert [key for key, _ in problems] == [breaker]


URL_SHAPES = {
    "userinfo": "redis://:${probe_key}@redis:6379/0",
    "host": "https://${probe_key}.r2.cloudflarestorage.com",
    "path": "https://hc-ping.com/${probe_key}/pi-peer-backup",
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
    assert url_reserved({"v": f"{scheme}://{run}${{{KEY}}}"}).keys() == {KEY}
    assert url_reserved({"v": f"{scheme}://{run}{gap}${{{KEY}}}"}) == {}


@given(value=URL_SAFE, shape=st.sampled_from(sorted(URL_SHAPES)))
def test_a_value_free_of_url_reserved_characters_passes_inside_a_url(value, shape):
    assert url_problems({KEY: value}, _expected(URL_SHAPES[shape])) == []


@given(
    head=URL_SAFE,
    char=st.sampled_from(URL_RESERVED),
    tail=URL_SAFE,
    shape=st.sampled_from(sorted(URL_SHAPES)),
)
def test_a_url_reserved_character_inside_a_url_is_always_refused(
    head, char, tail, shape
):
    problems = url_problems({KEY: head + char + tail}, _expected(URL_SHAPES[shape]))
    assert [key for key, _ in problems] == [KEY]


@given(
    before=BEFORE_QUERY,
    after=URL_RUN,
    head=URL_SAFE,
    char=st.sampled_from(QUERY_RESERVED),
    tail=URL_SAFE,
)
def test_a_query_reserved_character_after_the_urls_question_mark_is_refused(
    before, after, head, char, tail
):
    field = f"https://{before}?{after}${{{KEY}}}"
    problems = url_problems({KEY: head + char + tail}, _expected(field))
    assert [key for key, _ in problems] == [KEY]


@given(
    before=BEFORE_QUERY,
    after=URL_RUN,
    head=URL_SAFE,
    char=st.sampled_from(QUERY_RESERVED),
    tail=URL_SAFE,
)
def test_a_query_reserved_character_before_the_urls_question_mark_passes(
    before, after, head, char, tail
):
    field = f"https://{before}${{{KEY}}}{after}"
    assert url_problems({KEY: head + char + tail}, _expected(field)) == []


@given(value=st.text(), shape=st.sampled_from(sorted(NOT_URL_SHAPES)))
def test_any_value_placed_outside_a_url_passes_the_url_check(value, shape):
    assert url_problems({KEY: value}, _expected(NOT_URL_SHAPES[shape])) == []
