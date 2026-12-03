from datetime import UTC, datetime

from dev.backprop_lib import landing_signal

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
DAY = 86400.0
OUTCOME = (
    'class Verdict:\n    SETTLED = "settled"\n    DEPLOY_FAILED = "deploy-failed"\n'
)


def _row(pr, verdict, days_ago=1.0, rc=1, host="daniel-box"):
    return {
        "pr": str(pr),
        "at": NOW - DAY * days_ago,
        "rc": rc,
        "line": f"VERDICT: {verdict} (PR #{pr})",
        "host": host,
    }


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
