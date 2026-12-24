"""`grade` lets the next nomination land exactly after a finished unit whose line says it may.

The exit status is drawn freely, because systemd reports 0 for a refusal once it has unloaded the
unit, so no decision may rest on it.
"""

import agent_toolbox
import host_lib
import run_requests
from hypothesis import given
from hypothesis import strategies as st

_words = st.text(st.characters(codec="utf-8", exclude_characters="\n\r"), max_size=40)
_goes_on = st.sampled_from(("settled", "nothing-to-deploy"))
_stops = st.sampled_from(("refused", "unhealthy", "ci-red", "deferred", "none"))
_verdicts = st.one_of(
    st.tuples(st.just("REFUSED: "), _words, st.just((False, True))),
    st.tuples(_goes_on.map("VERDICT: {} (".format), _words, st.just((True, True))),
    st.tuples(_stops.map("VERDICT: {} (".format), _words, st.just((False, False))),
    st.tuples(st.just("PENDING"), st.just(""), st.just((False, False))),
)
_finished = st.sampled_from(("success", "exit-code"))
_heads = st.text("0123456789abcdef", min_size=38, max_size=42)
_cut_short = st.sampled_from(("timeout", "signal", "oom-kill", "core-dump", ""))
_statuses = st.integers(min_value=-1, max_value=255)


@given(result=_finished, status=_statuses, verdict=_verdicts)
def test_a_finished_landing_is_graded_by_its_line_whatever_its_status(
    result, status, verdict
):
    start, rest, expected = verdict
    graded = run_requests.grade(host_lib.UnitEnd(result, status), f"{start}{rest}x\n")
    assert (graded.landed, graded.go_on) == expected


@given(result=_cut_short, status=_statuses, verdict=_verdicts)
def test_a_landing_systemd_cut_short_stops_the_run_whatever_its_line(
    result, status, verdict
):
    start, rest, _ = verdict
    graded = run_requests.grade(host_lib.UnitEnd(result, status), f"{start}{rest}x\n")
    assert (graded.landed, graded.go_on) == (False, False)


@given(result=_finished, head=_heads, master=_heads, rest=_words)
def test_only_a_marked_refusal_naming_whole_shas_may_be_retried(
    result, head, master, rest
):
    end = host_lib.UnitEnd(result, 0)
    base = run_requests.grade(end, f"{agent_toolbox.STALE}{head}: {rest}x")
    whole = len(head) == 40
    assert base.retryable == (
        run_requests.Retryable(run_requests.STALE_BASE, head) if whole else None
    )
    code = run_requests.grade(end, f"{agent_toolbox.BEHIND}{master} at {head}: {rest}x")
    assert code.retryable == (
        run_requests.Retryable(run_requests.STALE_CODE, head, master)
        if whole and len(master) == 40
        else None
    )
    other = run_requests.grade(end, f"{agent_toolbox.REFUSED}{rest} {head}: ")
    assert other.retryable is None
    for graded in (base, code, other):
        assert (graded.landed, graded.go_on) == (False, True)
