"""Properties of `verdict_log.parse` over record files that mix valid lines with garbage.

`parse` keeps one record per PR, the last line written for it, and returns the records with
the newest `at` first. A line that is not a whole record is skipped and never raises, because
one torn write or foreign line must not hide every other PR's verdict.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_verdict_log_properties.py
"""

import json

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.verdict_log import parse

_record = st.fixed_dictionaries(
    {
        "pr": st.sampled_from(["1", "2", "3", "10"]),
        "at": st.integers(min_value=0, max_value=2**40),
        "rc": st.integers(min_value=0, max_value=255),
        "line": st.text(),
    },
    optional={"cause": st.text()},
)
_json_value = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(),
    st.text(),
    st.lists(st.integers()),
)
# A record-shaped line whose `at` no int() accepts, so it can never count as a record.
_bad_at = st.sampled_from(
    [None, [], {}, "x", float("inf"), float("-inf"), float("nan")]
)
_near_record = st.fixed_dictionaries(
    {"at": _bad_at}, optional={k: _json_value for k in ("pr", "rc", "line")}
).map(json.dumps)
_text_line = st.text().filter(
    lambda s: len(s.splitlines()) <= 1 and not s.lstrip().startswith("{")
)
_line = st.one_of(
    _record.map(lambda r: ("valid", r)),
    st.one_of(_text_line, _near_record).map(lambda g: ("garbage", g)),
)


def _text(lines):
    return "\n".join(json.dumps(v) if kind == "valid" else v for kind, v in lines)


@example([("garbage", '{"pr": "1", "at": 1e999, "rc": 0, "line": "x"}')])
@given(st.lists(_line, max_size=30))
def test_parse_keeps_the_last_line_of_each_pr_and_skips_garbage(lines):
    last = {r["pr"]: {"cause": "", **r} for kind, r in lines if kind == "valid"}
    by_pr = sorted(parse(_text(lines)), key=lambda r: r["pr"])
    assert by_pr == sorted(last.values(), key=lambda r: r["pr"])


@given(st.lists(_line, max_size=30))
def test_parse_returns_the_newest_record_first(lines):
    stamps = [r["at"] for r in parse(_text(lines))]
    assert stamps == sorted(stamps, reverse=True)
