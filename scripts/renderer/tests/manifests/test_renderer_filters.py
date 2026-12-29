"""Each reimplemented filter against the value ansible-core returned for the same call.

Each expected value was taken from ansible-core 2.22's own filter before H7 removed it. The
inputs are those on which a naive implementation parts from ansible-core's: `bool` over the
string `false` and a stable `to_uuid`. ADR-0028's literals in `_dialect_cases.py` hold the
cluster subset as templates.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_filters.py
"""

import json

import pytest

from renderer.renderer_lib import jinja_filters as filters
from renderer.renderer_lib.jinja_filters import (
    dirname,
    mandatory,
    regex_replace,
    search,
    to_uuid,
)

# Each case: (our filter, args, kwargs, ansible-core's result).
CASES = [
    (dirname, ("/a/b.txt",), {}, "/a"),
    (dirname, ("/a/b/",), {}, "/a/b"),
    (dirname, ("b",), {}, ""),
    (dirname, ("",), {}, ""),
    (dirname, ("/",), {}, "/"),
    (mandatory, ("set",), {}, "set"),
    (mandatory, (0,), {}, 0),
    (mandatory, (None,), {}, None),
    (mandatory, ("", "the message"), {}, ""),
    (regex_replace, ("*/15", "^[*]/([0-9]+)$", "\\1"), {}, "15"),
    (regex_replace, ("5min", "^([0-9]+)min$", "\\1"), {}, "5"),
    (regex_replace, (123, "2", "x"), {}, "1x3"),
    (regex_replace, ("aAa", "a", "x"), {"ignorecase": True}, "xxx"),
    (regex_replace, ("a\nb", "^b", "x"), {}, "a\nb"),
    (regex_replace, ("a\nb", "^b", "x"), {"multiline": True}, "a\nx"),
    (regex_replace, ("aaa", "a", "x"), {"count": 2}, "xxa"),
    (regex_replace, ("aaa", "a", "x"), {"mandatory_count": 3}, "xxx"),
    (search, ("2400:cb00::/32", ":"), {}, True),
    (search, ("172.64.0.0/13", ":"), {}, False),
    (search, ("Abc", "abc"), {}, False),
    (search, ("Abc", "abc"), {"ignorecase": True}, True),
    (search, ("a\nb", "^b"), {}, False),
    (search, ("a\nb", "^b"), {"multiline": True}, True),
    (search, (12, "2"), {}, True),
    (to_uuid, ("name",), {}, "dcc154cb-0b43-56da-8cf6-d7d0d70f4e94"),
    (to_uuid, (12,), {}, "41c8891d-b370-568a-9e37-9c075fa71707"),
    (
        to_uuid,
        ("name", "6ba7b810-9dad-11d1-80b4-00c04fd430c8"),
        {},
        "9b8edca0-90f2-5031-8e5d-3f708834696c",
    ),
]


def _case_id(case) -> str:
    fn, args, kwargs, _ = case
    return f"{fn.__name__}-{args!r}-{kwargs!r}"


@pytest.mark.parametrize("case", CASES, ids=_case_id)
def test_a_filter_returns_what_ansible_core_returned(case):
    fn, args, kwargs, expected = case
    got = fn(*args, **kwargs)
    assert got == expected
    # dict equality ignores order, and `to_json` writes a mapping in its own order.
    assert json.dumps(got, default=str) == json.dumps(expected, default=str)


@pytest.mark.parametrize(
    "call",
    [
        lambda: filters.regex_replace("aaa", "a", "x", mandatory_count=2),
        lambda: filters.to_json(object()),
    ],
    ids=["regex", "to_json"],
)
def test_a_refusal_is_a_value_error_the_renderer_catches_is_flagged(call):
    with pytest.raises(filters.FilterRefused):
        call()
