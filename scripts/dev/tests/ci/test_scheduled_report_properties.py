"""`report` makes the one issue call its result calls for, whatever the result string.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/ci/test_scheduled_report_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.scheduled_report import REPORTS, report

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
