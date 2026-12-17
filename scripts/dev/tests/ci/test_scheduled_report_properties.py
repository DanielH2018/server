"""`report` makes the one issue call its result calls for, whatever the result string.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_scheduled_report_properties.py
"""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from dev.scheduled_report import REPORTS, has_stopped, report

_RESULTS = st.one_of(
    st.sampled_from(["success", "failure", "cancelled", "skipped", ""]), st.text()
)


@given(
    name=st.sampled_from(sorted(REPORTS)),
    result=_RESULTS,
    issue_open=st.booleans(),
)
def test_each_result_makes_the_one_call_it_calls_for(name, result, issue_open):
    spec = REPORTS[name]
    issues = [{"number": 7, "title": spec.title}] if issue_open else []
    calls = []
    report(
        "o/r",
        name,
        result,
        "https://run",
        ["tests/a/test_x.py"],
        run=lambda *a: calls.append(a[:2]),
        read=lambda *a: issues,
    )
    red = result == "failure" or (result == "cancelled" and spec.cancel_is_timeout)
    if red:
        expected = [("issue", "comment" if issue_open else "create")]
    elif result == "success" and issue_open:
        expected = [("issue", "close")]
    else:
        expected = []
    assert calls == expected


_NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)
_AGES = st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=30))


@given(limit=_AGES, added_age=_AGES)
def test_a_never_run_workflow_has_stopped_only_once_its_file_is_older_than_the_limit(
    limit, added_age
):
    stopped = has_stopped(limit, None, _NOW - added_age, _NOW)
    assert stopped == (added_age > limit)


@given(added_age=_AGES, newest_age=_AGES)
def test_a_scheduled_run_outranks_the_commit_that_added_the_workflow(
    added_age, newest_age
):
    limit = timedelta(days=2)
    assert has_stopped(limit, _NOW - newest_age, _NOW - added_age, _NOW) == (
        newest_age > limit
    )


@given(added_age=_AGES)
def test_a_missing_schedule_has_stopped_whatever_the_age(added_age):
    assert has_stopped(None, None, _NOW - added_age, _NOW)
