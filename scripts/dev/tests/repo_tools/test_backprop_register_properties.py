"""`register.decide` over generated finding titles, and `register._written` over exit codes.

The titles that misled the first version were a fixed finding that names the alert in passing
(#8252) and a ruling whose title names only the host (#8234). These draw titles with the alert
name and the service at any position. The oracle reads the drawn title's
structure, never the matcher under test.

Run: uv run pytest scripts/dev/tests/repo_tools/test_backprop_register_properties.py
"""

import subprocess
from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from dev.backprop_lib import register
from dev.backprop_lib.register import Gap, Issue

ALERT = "FooDown"
SERVICE = "daniel-pi0"
NOW = datetime(2026, 12, 2, tzinfo=UTC).timestamp()
GAP = Gap(
    ALERT, SERVICE, " recurs", tuple(NOW - 3600 * i for i in range(8)), 5, "low", ""
)

_WORD = st.sampled_from(
    ["the", "flaps", "with", "load", "a", "unit", "fires", "queue", "wg-easy's", "SD"]
)
_WORDS = st.lists(_WORD, max_size=6).map(" ".join)


@given(before=_WORDS.filter(bool), after=_WORDS)
def test_a_fixed_finding_whose_title_does_not_open_with_the_alert_is_never_judged(
    before, after
):
    title = f"{before} {ALERT} {after}".strip()
    issue = Issue(1, title, "fixed", "2026-11-20")
    assert register.decide(GAP, [issue]).kind == "open"


@given(
    before=_WORDS,
    after=_WORDS,
    outcome=st.sampled_from(["not planned", "accepted", "refuted"]),
)
def test_a_ruling_that_names_the_service_anywhere_in_its_title_silences_the_alert(
    before, after, outcome
):
    title = f"{before} {SERVICE} {after}".strip()
    action = register.decide(GAP, [Issue(1, title, outcome, "2026-11-20")])
    assert action.kind == "skip"


@given(
    words=_WORDS,
    outcome=st.sampled_from(["not planned", "accepted", "refuted", "fixed"]),
)
def test_an_open_finding_that_names_the_alert_is_touched_whatever_else_is_closed(
    words, outcome
):
    closed = Issue(1, f"{SERVICE} {words}", outcome, "2026-11-20")
    open_ = Issue(2, f"{ALERT} ({SERVICE}) {words}", "open", None)
    assert register.decide(GAP, [closed, open_]).issue == open_


_SUFFIXES = sorted(register.TITLE_SUFFIXES.values())


@given(
    suffixes=st.lists(st.sampled_from(_SUFFIXES), min_size=2, max_size=2, unique=True),
    outcome=st.sampled_from(["open", "not planned", "accepted", "refuted", "fixed"]),
)
def test_another_signals_finding_on_the_same_subject_never_decides_the_gap(
    suffixes, outcome
):
    own, other = suffixes
    gap = Gap(ALERT, SERVICE, own, GAP.starts, 5, "low", "")
    theirs = Issue(1, f"{ALERT} ({SERVICE}){other}", outcome, "2026-11-20")
    assert register.decide(gap, [theirs]).kind == "open"
    mine = Issue(2, gap.title, "open", None)
    assert register.decide(gap, [theirs, mine]).issue == mine


_ISSUE = st.builds(
    Issue,
    st.integers(1, 9999),
    st.sampled_from(
        [f"{ALERT} ({SERVICE}) fires", f"flaps with {ALERT}", f"{SERVICE} load", "Bar"]
    ),
    st.sampled_from(["open", "not planned", "accepted", "refuted", "fixed"]),
    st.just("2026-11-20"),
)


@given(issues=st.lists(_ISSUE, max_size=4), other=st.sampled_from(_SUFFIXES))
def test_a_full_page_files_nothing_new_and_changes_no_other_decision(issues, other):
    """Padding the page with hits that decide nothing turns only a new filing into a skip."""
    filler = Issue(1, f"{ALERT} ({SERVICE}){other}", "fixed", "2026-11-20")
    padding = [filler] * (register.SEARCH_LIMIT - len(issues))
    short = register.decide(GAP, issues)
    full = register.decide(GAP, [*issues, *padding])
    if short.kind in {"open", "regression"}:
        assert full.kind == "skip" and "cut off" in full.reason
    else:
        assert full == short


@given(
    code=st.integers(0, 5) | st.integers(-15, 255),
    kind=st.sampled_from(["open", "touch", "regression", "comment"]),
    stdout=st.text(),
    stderr=st.text(),
)
def test_a_write_fails_unless_it_exits_0_or_the_register_refuses_an_action(
    code, kind, stdout, stderr
):
    proc = subprocess.CompletedProcess([], code, stdout, stderr)
    fine = code == 0 or (code == 3 and kind != "comment")
    assert register._written(proc, "svc/FooDown", kind).failed == (not fine)
