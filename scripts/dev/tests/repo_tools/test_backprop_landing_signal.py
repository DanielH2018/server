from datetime import UTC, datetime

from dev.backprop_lib import landing_signal
from dev.backprop_lib.landing_signal import Landing

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
DAY = 86400.0
OUTCOME = (
    'class Verdict:\n    SETTLED = "settled"\n    DEPLOY_FAILED = "deploy-failed"\n'
    'class Cause:\n    SOAK_FAILED = "soak-failed"\n    TAG_MISS = "tag-miss"\n'
)


def _row(pr, verdict, days_ago=1.0, rc=1, host="daniel-box", cause=""):
    return Landing(
        str(pr), NOW - DAY * days_ago, rc, f"VERDICT: {verdict} (PR #{pr})", host, cause
    )


def test_a_failing_verdict_that_ends_three_prs_is_a_gap_cited_at_its_member():
    rows = [_row(n, "deploy-failed") for n in (1, 2, 3)]
    gaps = landing_signal.find_gaps(rows, NOW, OUTCOME)
    assert [(g.name, g.count, g.cite) for g in gaps] == [
        ("landing-deploy-failed", 3, "scripts/deploy_tools/land_lib/outcome.py:3")
    ]


def test_a_failing_verdict_on_two_prs_is_not_a_gap():
    rows = [_row(n, "deploy-failed") for n in (1, 2)]
    assert landing_signal.find_gaps(rows, NOW, OUTCOME) == []


def test_pipeline_successes_pr_specific_verdicts_old_rows_and_live_refusals_are_not_counted():
    rows = [
        *[_row(n, "settled") for n in (1, 2, 3)],
        *[_row(n, "merge-conflict") for n in (4, 5, 6)],
        *[_row(n, "pr-ci-red") for n in (7, 8, 9)],
        *[_row(n, "deploy-failed", days_ago=8) for n in (10, 11, 12)],
        *[_row(n, "refused", rc=75) for n in (13, 14, 15)],
    ]
    assert landing_signal.find_gaps(rows, NOW, OUTCOME) == []


def test_held_promotions_and_refusals_that_describe_the_pr_are_not_counted():
    rows = [
        *[_row(n, "deploy-failed", cause="promote-held") for n in (1, 2, 3)],
        *[_row(n, "refused", cause="needs-approval") for n in (4, 5)],
        _row(6, "refused", cause="pr-closed"),
    ]
    assert landing_signal.find_gaps(rows, NOW, OUTCOME) == []


def test_a_failed_soak_and_a_cause_less_record_still_count():
    rows = [
        _row(1, "deploy-failed", cause="soak-failed"),
        *[_row(n, "deploy-failed") for n in (2, 3)],
    ]
    gaps = landing_signal.find_gaps(rows, NOW, OUTCOME)
    assert [(g.name, g.count) for g in gaps] == [("landing-deploy-failed", 3)]
    assert (
        "cause soak-failed" in gaps[0].detail and "cause unrecorded" in gaps[0].detail
    )


def test_a_gap_counts_its_prs_by_cause_and_cites_each_cause():
    rows = [
        *[_row(n, "deploy-failed", cause="soak-failed") for n in (1, 2)],
        _row(3, "deploy-failed", cause="tag-miss"),
        _row(4, "deploy-failed"),
    ]
    (gap,) = landing_signal.find_gaps(rows, NOW, OUTCOME)
    by_cause = [line for line in gap.detail.splitlines() if line.startswith("- cause ")]
    assert by_cause == [
        "- cause soak-failed: 2 PR(s), declared at "
        "`scripts/deploy_tools/land_lib/outcome.py:5`",
        "- cause unrecorded: 1 PR(s)",
        "- cause tag-miss: 1 PR(s), declared at "
        "`scripts/deploy_tools/land_lib/outcome.py:6`",
    ]


def test_parse_reads_the_recorded_cause():
    rows = [
        {
            "pr": "1",
            "at": NOW,
            "rc": 1,
            "line": "VERDICT: refused",
            "cause": "pr-closed",
        }
    ]
    assert [r.cause for r in landing_signal.parse(rows)] == ["pr-closed"]


def test_the_notes_name_each_counted_pr_and_count_the_rest_by_cause():
    rows = [
        _row(1, "deploy-failed", days_ago=3, cause="soak-failed"),
        *[_row(n, "deploy-failed", days_ago=n) for n in (2, 4)],
        *[_row(n, "deploy-failed", cause="promote-held") for n in (5, 6)],
        _row(7, "refused", cause="needs-approval"),
        _row(8, "unhealthy"),
    ]
    assert landing_signal.counted_notes(rows, NOW) == [
        "landing-deploy-failed counts #2, #1, #4",
        "not counted: 1 needs-approval, 2 promote-held",
    ]


def test_landings_that_gave_up_waiting_are_a_gap():
    rows = [_row(n, "ci-timeout", rc=75) for n in (1, 2, 3)]
    gaps = landing_signal.find_gaps(rows, NOW, OUTCOME)
    assert [(g.name, g.count) for g in gaps] == [("landing-ci-timeout", 3)]
