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


def test_every_cause_with_its_own_next_action_has_its_own_sentence():
    assert set(outcome.STEPS) <= set(outcome.NEXT)
    general = [key for key in outcome.NEXT if key[1] and key not in outcome.STEPS]
    assert general == []


def test_the_sentence_follows_the_cause_then_the_exit_code_then_the_verdict():
    refused = outcome.Verdict.REFUSED
    assert "operator's review" in outcome.step(refused, "needs-approval", 77)
    assert "landing rule" in outcome.step(refused, "", 75)
    assert outcome.step(refused, "pr-closed", 1) == outcome.HINTS[refused][1]
    assert outcome.step("not-a-verdict", "", 1) == ""


def test_a_refusal_before_the_merge_reruns_and_any_other_refusal_needs_a_fix():
    refused = outcome.Verdict.REFUSED
    assert outcome.next_action(refused, "", 75) == outcome.Next.RERUN
    assert outcome.next_action(refused, "", 1) == outcome.Next.FIX_AND_RERUN
    assert outcome.next_action(refused, "landing-live", 75) == outcome.Next.FOLLOW_LAND
    assert outcome.next_action(refused, "read-failed", 1) == outcome.Next.RERUN
    # Fan-out reads `next=done` as landed, and a closed PR landed nothing.
    assert outcome.next_action(refused, "pr-closed", 1) == outcome.Next.FIX_AND_RERUN
    deferred = outcome.Verdict.DEFERRED
    assert outcome.next_action(deferred, "", 75) == outcome.Next.DONE
    assert outcome.next_action(deferred, "gate-unreadable", 75) == outcome.Next.RERUN


def test_an_unknown_verdict_is_refused():
    with pytest.raises(ValueError, match="unknown verdict"):
        outcome.Outcome(1, "x", "not-a-verdict")


def test_a_refusal_states_its_sentence_and_pr_number_once(landing, capsys):
    ln, _ = landing()
    with pytest.raises(outcome.Outcome) as exc:
        ln.die("the tick refused the range", 1)
    exc.value.emit()
    cap = capsys.readouterr()
    both = cap.out + cap.err
    assert both.count("the tick refused the range") == 1, both
    assert both.count("PR #999") <= 1, both
    assert "VERDICT: refused" in cap.out, both
