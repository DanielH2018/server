"""`parse_merged_before` over generated `gh pr list --json url,mergedAt` output.

The urls it returns are those of the PRs merged strictly before `launched_at`, in input order, so
the result is a subset of the input and grows with `launched_at`. Input it cannot read gives
`[]`, never an exception. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_branch_pr_merged_before_properties.py
"""

import json
from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from dev.fanout_lib.branch_pr import parse_merged_before

_LAUNCHED = datetime(2026, 12, 1, tzinfo=UTC)
# Seconds from `_LAUNCHED`, small enough that a merge lands exactly on it, or None for an open PR.
_OFFSETS = st.lists(st.none() | st.integers(-3, 3), max_size=8)


def _rows(offsets: list[int | None]) -> list[dict]:
    return [
        {
            "url": f"https://github.com/o/r/pull/{index}",
            "mergedAt": None
            if offset is None
            else (_LAUNCHED + timedelta(seconds=offset)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for index, offset in enumerate(offsets)
    ]


def _not_iso(text: str) -> bool:
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return True
    return False


@given(offsets=_OFFSETS, shift=st.integers(-2, 2))
def test_the_result_is_the_urls_merged_strictly_before_launch_in_input_order(
    offsets: list[int | None], shift: int
):
    launched = _LAUNCHED + timedelta(seconds=shift)
    rows = _rows(offsets)
    got = parse_merged_before(json.dumps(rows), launched.isoformat())
    assert got == [
        row["url"]
        for row, offset in zip(rows, offsets, strict=True)
        if offset is not None and offset < shift
    ]


@given(offsets=_OFFSETS, earlier=st.integers(-4, 4), later=st.integers(0, 4))
def test_a_later_launch_never_loses_a_url(
    offsets: list[int | None], earlier: int, later: int
):
    stdout = json.dumps(_rows(offsets))
    first = parse_merged_before(
        stdout, (_LAUNCHED + timedelta(seconds=earlier)).isoformat()
    )
    second = parse_merged_before(
        stdout, (_LAUNCHED + timedelta(seconds=earlier + later)).isoformat()
    )
    assert set(first) <= set(second)


@given(
    offsets=_OFFSETS,
    garbage=st.text(),
    scalar=st.sampled_from(["null", "5", "true", '"text"']),
    bad_time=st.text().filter(_not_iso),
    which=st.sampled_from(["not json", "scalar", "row without url", "bad launch"]),
)
def test_input_it_cannot_read_gives_an_empty_list(
    offsets: list[int | None], garbage: str, scalar: str, bad_time: str, which: str
):
    rows = _rows(offsets)
    launched = (_LAUNCHED + timedelta(seconds=1)).isoformat()
    if which == "not json":
        stdout = garbage + "("
    elif which == "scalar":
        stdout = scalar
    elif which == "row without url":
        stdout = json.dumps([*rows, {"mergedAt": "2026-11-30T00:00:00Z"}])
    else:
        stdout, launched = json.dumps(rows), bad_time
    assert parse_merged_before(stdout, launched) == []
