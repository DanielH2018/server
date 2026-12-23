"""Outcome carries verdict and exit code together, and refuses the shapes that mis-count.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_outcome.py
"""

import pytest

from deploy_tools.land_lib import outcome


def test_an_exit_75_outcome_must_name_a_verdict():
    with pytest.raises(ValueError, match="must name a verdict"):
        outcome.Outcome(75, "gave up")
    assert outcome.Outcome(75, "gave up", "ci-timeout").verdict == "ci-timeout"


def test_every_verdict_has_a_next_action():
    missing = [v for v in outcome.Verdict if (v, None) not in outcome.NEXT]
    assert missing == []


def test_a_cause_that_decides_overrides_its_verdicts_next_action():
    deferred = outcome.Verdict.DEFERRED
    assert outcome.next_action(deferred, "", 75) == outcome.Next.DONE
    assert outcome.next_action(deferred, "gate-stale", 75) == outcome.Next.RERUN


def test_a_refusal_before_the_merge_reruns_and_any_other_refusal_needs_a_fix():
    refused = outcome.Verdict.REFUSED
    assert outcome.next_action(refused, "", 75) == outcome.Next.RERUN
    assert outcome.next_action(refused, "", 1) == outcome.Next.FIX_AND_RERUN
    assert outcome.next_action(refused, "landing-live", 75) == outcome.Next.FOLLOW_LAND
    assert outcome.next_action(refused, "read-failed", 1) == outcome.Next.RERUN
    # Fan-out reads `next=done` as landed, and a closed PR landed nothing.
    assert outcome.next_action(refused, "pr-closed", 1) == outcome.Next.FIX_AND_RERUN


def test_an_unknown_verdict_is_refused():
    with pytest.raises(ValueError, match="unknown verdict"):
        outcome.Outcome(1, "x", "not-a-verdict")


def test_emit_prints_the_error_only_in_the_verdict_line(capsys):
    outcome.Outcome(1, "PR #7 — CI is red", "ci-red", error="CI is red").emit()
    cap = capsys.readouterr()
    assert cap.err == ""
    assert cap.out == "VERDICT: ci-red (PR #7 — CI is red)\n"


def test_a_verdictless_outcome_prints_no_verdict_line(capsys):
    outcome.Outcome(2, "PR #7 — bad", error="bad").emit()
    assert "VERDICT" not in capsys.readouterr().out
