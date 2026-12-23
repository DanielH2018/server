"""The dotfiles repo's Mac test on main: a failure, a long wait, and a GitHub that does not answer.

The macOS job records are shaped as the jobs API answered for real runs: one GitHub found no
Mac for has no steps, and one that ran and failed has them.
"""

from dataclasses import replace
from datetime import UTC, datetime

import checks.dotfiles_mac as mac
import pytest
from _fake_sources import FakeSources
from bridge.types import CheckResult

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=UTC).timestamp()
STEPS = [{"name": "Set up job"}]
NO_MAC = {"conclusion": "cancelled", "steps": []}
PASSED = {"conclusion": "success", "steps": STEPS}
FAILED = {"conclusion": "failure", "steps": STEPS}
STOPPED = {"conclusion": "cancelled", "steps": STEPS}


@pytest.fixture
def armed(cfg):
    return replace(cfg, DEPLOY_PIPELINE_GITHUB_TOKEN="t")


def _sources(*runs):
    """GitHub's answers for `(title, hours ago, macOS job)` runs, newest first. None still runs."""
    listed = [
        {
            "id": n,
            "head_sha": str(n) * 40,
            "display_title": title,
            "status": "completed" if job else "in_progress",
            "created_at": datetime.fromtimestamp(NOW - hours * 3600, UTC).isoformat(),
        }
        for n, (title, hours, job) in enumerate(runs, 1)
    ]
    answers = {
        mac.JOBS_URL % n: {
            "jobs": [
                {"labels": ["ubuntu-26.04"], "conclusion": "success", "steps": STEPS},
                {"labels": ["macos-26"], **(job or {})},
            ]
        }
        for n, (_, _, job) in enumerate(runs, 1)
    }
    answers[mac.RUNS_URL] = {"workflow_runs": listed}
    return FakeSources(get_json_cached=lambda url, headers: answers[url])


def test_a_failure_names_every_landing_since_the_last_pass(armed):
    src = _sources(
        ("Newest", 1, NO_MAC),
        ("Broken", 2, FAILED),
        ("Good", 3, PASSED),
        ("Old", 4, FAILED),
    )
    result = CheckResult.of(mac.check_dotfiles_mac_test(armed, src, NOW))
    assert not result.ok
    assert "failed on main at 22222222 Broken" in result.msg
    assert result.details == ("11111111 Newest", "22222222 Broken")


def test_a_mac_test_stopped_after_it_started_is_a_failure(armed):
    ok, _ = mac.check_dotfiles_mac_test(armed, _sources(("A", 1, STOPPED)), NOW)
    assert not ok


def test_a_later_pass_clears_an_older_failure(armed):
    src = _sources(("Fix", 1, PASSED), ("Broken", 2, FAILED))
    assert mac.check_dotfiles_mac_test(armed, src, NOW)[0]


@pytest.mark.parametrize(("hours", "ok"), [(23, True), (25, False)])
def test_the_oldest_untested_landing_sets_the_wait(armed, hours, ok):
    src = _sources(
        ("Running", 0, None), ("Waiting", hours, NO_MAC), ("Good", 90, PASSED)
    )
    result = CheckResult.of(mac.check_dotfiles_mac_test(armed, src, NOW))
    assert result.ok is ok
    assert ok or "2222222 Waiting" in result.msg


def test_a_quiet_week_after_a_pass_is_up(armed):
    assert mac.check_dotfiles_mac_test(armed, _sources(("Good", 200, PASSED)), NOW)[0]


def test_an_unreadable_github_is_held_for_an_hour_then_down(armed):
    def refuse(url, headers):
        raise RuntimeError("HTTP 502")

    src = FakeSources(get_json_cached=refuse)
    cycles = armed.DOTFILES_CI_UNREADABLE_CONSECUTIVE
    verdicts = [mac.check_dotfiles_mac_test(armed, src, NOW)[0] for _ in range(cycles)]
    assert verdicts == [True] * (cycles - 1) + [False]


def test_a_run_without_one_macos_job_is_unreadable_not_passed(armed):
    src = _sources(("A", 1, PASSED))
    answer = src.get_json_cached(mac.JOBS_URL % 1, {})
    assert isinstance(answer, dict)
    answer["jobs"] = []
    with pytest.raises(RuntimeError, match="0 macOS jobs"):
        mac.read_landings(armed, src)
