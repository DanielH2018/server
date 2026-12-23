"""A touch or a reopen replaces only the detail its own source filed, and keeps what the
register reads. Any other re-file leaves the body and comments instead.

The seed and the example count come from `tests/hypothesis_profiles.py`.
"""

from dataclasses import replace

from hypothesis import assume, given
from hypothesis import strategies as st

from dev.findings_lib.issue_model import (
    find_by_fingerprint,
    parse_verify_by,
    trailer,
    verify_by_section,
    with_detail,
)
from dev.findings_lib.plans import REFILED, plan_open, plan_touch
from _findings_fakes import make_issue, typed

FP = "0123456789ab"

_lines = st.lists(
    st.text(st.characters(codec="utf-8", exclude_categories=("Cs", "Cc")), max_size=40),
    min_size=1,
    max_size=5,
).map("\n".join)
details = _lines.filter(lambda t: t.strip() and "Verify-by" not in t and "---" not in t)


def _filed(detail: str, verify_by: str | None) -> str:
    body = detail
    if verify_by:
        body += verify_by_section(verify_by)
    return body + trailer(FP, "backprop")


@given(details, details, st.one_of(st.none(), st.just("Run backprop.py alerts.")))
def test_a_refreshed_body_holds_the_new_detail_and_keeps_what_the_register_reads(
    old, new, verify_by
):
    body = with_detail(_filed(old, verify_by), new, "backprop")
    assert body is not None
    assert body.startswith(new.strip())
    assert parse_verify_by(body) == parse_verify_by(_filed(old, verify_by))
    filed = replace(typed(make_issue(1, fp=FP)), body=body)
    assert find_by_fingerprint([filed], FP) is filed


@given(details, details, details)
def test_the_latest_refresh_alone_decides_the_body(first, second, third):
    filed = _filed(first, "Run backprop.py alerts.")
    once = with_detail(filed, second, "backprop")
    assert once is not None
    twice = with_detail(once, third, "backprop")
    assert twice == with_detail(filed, third, "backprop")


@given(details, st.integers(min_value=0, max_value=6))
def test_a_touch_with_detail_still_counts_one_sighting(detail, seen):
    raw = make_issue(
        1, fp=FP, comments=tuple(f"Re-observed by s{i}" for i in range(seen))
    )
    note = plan_touch(typed(raw), "backprop", detail)[-1][-1]
    assert note.startswith(f"Re-observed by backprop (sighting {seen + 2}).")


@given(
    details, details, st.sampled_from(["session", "review-2026-12-02", "backprop-x"])
)
def test_a_body_another_source_filed_or_with_no_trailer_is_never_replaced(
    old, new, other
):
    assert (
        with_detail(_filed(old, None).replace("backprop", other), new, "backprop")
        is None
    )
    assert with_detail(old, new, "backprop") is None


@given(details, details, st.one_of(st.none(), st.just("Run backprop.py alerts.")))
def test_a_reopen_by_the_filing_source_carries_the_regression_detail(
    old, new, verify_by
):
    raw = make_issue(1, state="CLOSED", fp=FP)
    raw["body"] = _filed(old, verify_by)
    _, _, plans = plan_open(
        typed(raw), title="T", body=new, labels=["claude"], fp=FP, source="backprop"
    )
    edit = plans[0]
    assert (edit[:3], plans[-1]) == (["issue", "edit", "1"], ["issue", "reopen", "1"])
    assert edit[edit.index("--body") + 1] == with_detail(raw["body"], new, "backprop")


@given(details, details)
def test_a_reopen_by_a_session_never_rewrites_a_session_filed_body(old, new):
    raw = make_issue(1, state="CLOSED", fp=FP)
    raw["body"] = _filed(old, None).replace("backprop", "session")
    _, _, plans = plan_open(
        typed(raw), title="T", body=new, labels=["claude"], fp=FP, source="session"
    )
    assert plans[-1] == ["issue", "reopen", "1"]
    assert not [argv for argv in plans if argv[1] == "edit"]


def _refiles(plans: list[list[str]]) -> list[str]:
    bodies = [
        argv[argv.index("--body") + 1]
        for argv in plans
        if argv[:2] == ["issue", "comment"]
    ]
    return [b for b in bodies if b.startswith(REFILED)]


@given(
    details,
    details,
    st.one_of(st.none(), st.just("Run backprop.py alerts.")),
    st.sampled_from(["session", "backprop", "review-2026-12-02"]),
    st.sampled_from(["OPEN", "CLOSED"]),
)
def test_a_refile_that_leaves_the_body_comments_once_per_new_detail(
    old, new, verify_by, source, state
):
    assume(state == "OPEN" or source != "backprop")
    raw = make_issue(1, state=state, fp=FP)
    raw["body"] = _filed(old, verify_by)
    _, _, plans = plan_open(
        typed(raw), title="T", body=new, labels=["claude"], fp=FP, source=source
    )
    assert not [argv for argv in plans if argv[:2] == ["issue", "edit"]]
    refiles = _refiles(plans)
    assert len(refiles) == (new.strip() != old.strip())
    raw["comments"] = [
        *raw["comments"],
        *({"body": b, "authorAssociation": "OWNER"} for b in refiles),
    ]
    _, _, again = plan_open(
        typed(raw), title="T", body=new, labels=["claude"], fp=FP, source=source
    )
    assert _refiles(again) == []
