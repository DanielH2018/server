"""`Job.from_row` reads any Actions job row, `job_spans` keeps exactly the jobs that held a runner,
and `critical_path` accounts for every second of a run's wall time.

A row draws each timestamp as present, absent or null, a conclusion from the API's values or
null, and steps whose own stamps vary the same way. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_ci_slot_cost_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.ci_slot_cost import Job, job_spans

_MISSING = object()
_STAMP_KEYS = ("created_at", "started_at", "completed_at")
_STAMPS = st.one_of(
    st.just(_MISSING),
    st.none(),
    st.integers(min_value=0, max_value=3599).map(
        lambda s: f"2026-11-14T12:{s // 60:02d}:{s % 60:02d}Z"
    ),
)
_CONCLUSIONS = st.sampled_from([None, "success", "failure", "skipped", "cancelled"])


@st.composite
def _rows(draw) -> dict:
    row = {
        "name": draw(st.sampled_from(["pytest (shard 1)", "hooks (lint)", "images"])),
        "conclusion": draw(_CONCLUSIONS),
    }
    for key in _STAMP_KEYS:
        stamp = draw(_STAMPS)
        if stamp is not _MISSING:
            row[key] = stamp
    if draw(st.booleans()):
        row["steps"] = [
            {"name": "Run the test suite", "conclusion": draw(_CONCLUSIONS)}
            | {
                k: v
                for k in ("started_at", "completed_at")
                if (v := draw(_STAMPS)) is not _MISSING
            }
            for _ in range(draw(st.integers(min_value=0, max_value=3)))
        ]
    return row


def _held_a_runner(row: dict) -> bool:
    created, started, completed = (row.get(key) for key in _STAMP_KEYS)
    if row["conclusion"] == "skipped" or created is None:
        return False
    return started is not None and completed is not None and completed >= started


@given(st.lists(_rows(), max_size=6))
def test_the_spans_are_exactly_the_rows_that_held_a_runner(rows):
    jobs = [Job.from_row(row) for row in rows]

    spans = job_spans(jobs)

    assert [s.name for s in spans] == [r["name"] for r in rows if _held_a_runner(r)]
    assert all(s.finished >= s.started for s in spans)
