#!/usr/bin/env python3
"""Executing tests for the Longhorn backup-plane heartbeat's pure decision core.

Every arm gets an `..._is_clean` / `..._is_flagged` pair (CLAUDE.md's red-proof rule): one input
that must read UP, and one that must read DOWN naming that specific arm — so a guard that stopped
matching (fires on everything, or on nothing) fails its own test rather than reading green
forever. The reasoning behind each threshold is documented in
longhorn_backup_health_logic.py and in longhorn-backup-health.sh.j2's header.

The I/O layer is pinned by real subprocess runs in `test_longhorn_backup_health_reader.py`.

Run: uv run pytest scripts/lib/tests/longhorn/test_longhorn_backup_health.py
"""

import pytest

from lib.longhorn_lib import longhorn_backup_health_logic as logic

HOUR = 3600.0
DAY = 86400.0
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z-ish; fixed so every test is deterministic.


# Check 1: backup target availability


def test_target_availability_is_clean_when_all_armed_targets_report_true():
    problems = logic.check_target_availability(
        {"default": {"raw": "true", "reason": ""}}
    )
    assert problems == []


def test_target_availability_is_flagged_when_a_target_is_unavailable():
    problems = logic.check_target_availability(
        {"default": {"raw": "false", "reason": "backup target URL is empty"}}
    )
    assert problems == [
        (1, "backup target default unavailable: backup target URL is empty")
    ]


# Check 2: freshness


def test_freshness_is_clean_when_the_newest_backup_is_within_bounds():
    problem, age_s = logic.check_freshness("2027-01-15T06:00:00Z", NOW, 30 * HOUR, 30)
    assert problem is None
    assert age_s == HOUR * 2


def test_freshness_is_flagged_when_no_backups_exist():
    problem, _age_s = logic.check_freshness(None, NOW, 30 * HOUR, 30)
    assert problem == (1, "no backups exist")


def test_freshness_is_flagged_when_the_newest_backup_is_too_old():
    old = "2027-01-13T08:00:00Z"  # 48h before NOW
    problem, _age_s = logic.check_freshness(old, NOW, 30 * HOUR, 30)
    assert problem == (1, "newest backup is 48h old (limit 30h)")


def test_freshness_is_flagged_on_an_unparseable_timestamp():
    problem, _ = logic.check_freshness("not-a-timestamp", NOW, 30 * HOUR, 30)
    assert problem == (1, "unparseable backup timestamp: not-a-timestamp")


# Check 3: errored backups


def _backup(state, created, name="backup-abc123", vol="pvc-1"):
    return {
        "status": {"state": state},
        "metadata": {
            "name": name,
            "creationTimestamp": created,
            "labels": {"backup-volume": vol},
        },
    }


def test_errored_backups_is_clean_when_nothing_errored():
    assert (
        logic.check_errored_backups(
            [_backup("Completed", "2027-01-15T07:00:00Z")], NOW - 24 * HOUR, 24
        )
        is None
    )


def test_errored_backups_is_flagged_within_the_age_window():
    """A failed daily backup inside the age window is reported by name."""
    problem = logic.check_errored_backups(
        [_backup("Error", "2027-01-15T07:00:00Z")], NOW - 24 * HOUR, 24
    )
    assert problem == (2, "backups that failed in the last 24h: backup-abc123 (pvc-1)")


def test_errored_backups_self_clears_once_the_object_ages_out():
    """An Error object never prunes itself, so unbounded this would page forever."""
    old = "2027-01-01T00:00:00Z"
    assert (
        logic.check_errored_backups([_backup("Error", old)], NOW - 24 * HOUR, 24)
        is None
    )


def _completed(at, vol="pvc-1"):
    return {
        "status": {"state": "Completed", "volumeName": vol, "snapshotCreatedAt": at}
    }


def test_errored_backups_is_clean_once_a_newer_backup_of_the_volume_completed():
    items = [
        _backup("Error", "2027-01-15T06:00:00Z"),
        _completed("2027-01-15T07:00:00Z"),
    ]
    assert logic.check_errored_backups(items, NOW - 24 * HOUR, 24) is None


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_completed("2027-01-15T05:00:00Z"), id="an-older-backup"),
        pytest.param(
            _completed("2027-01-15T07:00:00Z", vol="pvc-2"), id="another-volume"
        ),
    ],
)
def test_errored_backups_is_flagged_without_a_newer_backup_of_the_volume(other):
    items = [_backup("Error", "2027-01-15T06:00:00Z"), other]
    assert logic.check_errored_backups(items, NOW - 24 * HOUR, 24) is not None


# Check 4: per-tier coverage


def _tier(
    coverage: list,
    *,
    target: str = "default",
    tier_since: str = "",
    tier: str = "daily",
    job: str = "daily-backup",
    max_age_h: int = 30,
    run_hhmm: str = "3:30",
    dow: str = "*",
    disarmed: frozenset[str] = frozenset(),
) -> logic.TierResult:
    """Judge one old volume, `ns/claim1`, against one tier; the daily one by default."""
    result = logic.TierResult()
    rows = [("pvc-1", "2027-01-01T00:00:00Z", "ns/claim1", target, tier_since)]
    logic.check_tier(
        result,
        rows,
        coverage,
        max_age_h * HOUR,
        tier,
        job,
        run_hhmm,
        dow,
        set(disarmed),
        NOW,
    )
    return result


FRESH_DAILY = [("pvc-1", "2027-01-15T06:00:00Z", "daily-backup")]


def test_coverage_is_clean_when_the_volume_has_a_fresh_tier_backup():
    result = _tier(FRESH_DAILY)
    assert logic.uncovered_problem(result) is None
    assert result.checked == 1


def test_coverage_is_flagged_when_the_tiers_own_job_has_gone_stale():
    """Matching by volume alone would borrow the daily evidence and hide a dead tier."""
    result = _tier(
        FRESH_DAILY,
        tier="weekly-d0",
        job="weekly-backup-d0",
        max_age_h=198,
        run_hhmm="4:30",
        dow="0",
    )
    problem = logic.uncovered_problem(result)
    assert problem is not None
    assert problem[0] == 3
    assert "ns/claim1 (weekly-d0, no backup from weekly-backup-d0)" in problem[1]


def test_coverage_suppresses_a_disarmed_targets_volume():
    result = _tier([], target="r2", disarmed=frozenset({"r2"}))
    assert logic.uncovered_problem(result) is None
    assert result.suppressed == 1


@pytest.mark.parametrize(
    ("coverage", "tier_since", "uncovered"),
    [
        pytest.param(
            [("pvc-1", "2027-01-10T00:00:00Z", "weekly-backup-d2")],
            "2027-01-15T07:50:00Z",
            None,
            id="moved-in-with-no-tier-backup-is-clean",
        ),
        pytest.param(
            [("pvc-1", "2027-01-10T00:00:00Z", "weekly-backup-d2")],
            "",
            "ns/claim1 (daily, no backup from daily-backup)",
            id="no-stamp-anchors-to-creation-and-is-flagged",
        ),
        pytest.param(
            [("pvc-1", "2027-01-10T03:30:00Z", "daily-backup")],
            "2027-01-15T07:50:00Z",
            None,
            id="returned-with-a-tier-backup-from-before-the-move-is-clean",
        ),
        pytest.param(
            [("pvc-1", "2027-01-10T03:30:00Z", "daily-backup")],
            "2027-01-12T00:00:00Z",
            "ns/claim1 (daily, 124h)",
            id="stamp-whose-first-run-has-passed-is-flagged",
        ),
    ],
)
def test_coverage_grace_anchors_to_the_tier_since_stamp(
    coverage, tier_since, uncovered
):
    """A volume created long ago that joined the tier moments ago is graced like a new one."""
    result = _tier(coverage, tier_since=tier_since, run_hhmm="9:00")
    if uncovered is None:
        assert logic.uncovered_problem(result) is None
        assert result.graced_seeded_vols == ["ns/claim1"]
        assert result.checked == 0
    else:
        assert result.uncovered == [uncovered]


# Check 5: recent-backup (B2 transaction) budget


def test_recent_budget_is_clean_within_budget():
    rows = [("pvc-1", "2027-01-15T07:00:00Z", "1048576")]
    n, total = logic.compute_recent_backups(rows, set(), NOW - DAY)
    assert logic.check_recent_budget(n, total, 16) is None


def test_recent_budget_is_flagged_over_budget():
    rows = [("pvc-%d" % i, "2027-01-15T07:00:00Z", "1048576") for i in range(17)]
    n, total = logic.compute_recent_backups(rows, set(), NOW - DAY)
    problem = logic.check_recent_budget(n, total, 16)
    assert problem is not None
    assert problem[0] == 4
    assert "17 backups in 24h exceeds the 16 budget" in problem[1]


def test_recent_budget_excludes_r2_routed_volumes():
    """R2 spends Cloudflare's allowance, not B2's — counting it inflates a B2-shaped budget."""
    rows = [("pvc-r2", "2027-01-15T07:00:00Z", "1048576")] * 20
    n, _ = logic.compute_recent_backups(rows, {"pvc-r2"}, NOW - DAY)
    assert n == 0


# Check 6: failed Jobs


def _job(name, failed_at=None, failed="True"):
    conditions = []
    if failed_at:
        conditions = [
            {"type": "Failed", "status": failed, "lastTransitionTime": failed_at}
        ]
    metadata = {"name": name, "creationTimestamp": "2027-01-01T00:00:00Z"}
    return {"metadata": metadata, "status": {"conditions": conditions}}


@pytest.mark.parametrize(
    "job",
    [
        pytest.param(_job("daily-backup-1"), id="no-condition"),
        pytest.param(
            _job("daily-backup-1", failed_at="2027-01-15T07:00:00Z", failed="False"),
            id="a-failed-condition-that-is-false",
        ),
        # Kubernetes keeps a failed Job, so without the age bound it pages forever.
        pytest.param(
            _job("daily-backup-1", failed_at="2027-01-10T07:00:00Z"),
            id="a-failure-older-than-the-window",
        ),
    ],
)
def test_failed_jobs_is_clean_when_nothing_failed_lately(job):
    assert logic.check_failed_jobs([job], [], {}, NOW - 24 * HOUR, 24) is None


def test_failed_jobs_is_flagged_within_the_window():
    problem = logic.check_failed_jobs(
        [_job("daily-backup-29775090", failed_at="2027-01-15T07:00:00Z")],
        [],
        {},
        NOW - 24 * HOUR,
        24,
    )
    assert problem == (
        2,
        "backup job(s) that failed in the last 24h: daily-backup-29775090",
    )


def _failed_backup_job(recurring_job):
    job = _job(f"{recurring_job}-1", failed_at="2027-01-15T06:00:00Z")
    job["metadata"]["labels"] = {"recurring-job.longhorn.io": recurring_job}
    return job


def test_failed_jobs_is_clean_once_every_volume_of_the_job_has_a_newer_backup():
    backups_after = [
        _completed("2027-01-15T07:00:00Z"),
        _completed("2027-01-15T07:00:00Z", vol="pvc-2"),
    ]
    assert (
        logic.check_failed_jobs(
            [_failed_backup_job("daily-backup")],
            backups_after,
            {"daily-backup": ["pvc-1", "pvc-2"]},
            NOW - 24 * HOUR,
            24,
        )
        is None
    )


@pytest.mark.parametrize(
    ("recurring_job", "volumes_by_job"),
    [
        pytest.param(
            "daily-backup",
            {"daily-backup": ["pvc-1", "pvc-2"]},
            id="one-volume-has-only-an-older-backup",
        ),
        pytest.param("daily-backup", {"daily-backup": []}, id="a-job-with-no-volume"),
        pytest.param("trim", {"daily-backup": ["pvc-1"]}, id="a-job-with-no-mapping"),
    ],
)
def test_failed_jobs_is_flagged_without_a_newer_backup(recurring_job, volumes_by_job):
    backup_items = [
        _completed("2027-01-15T07:00:00Z"),
        _completed("2027-01-15T05:00:00Z", vol="pvc-2"),
    ]
    assert (
        logic.check_failed_jobs(
            [_failed_backup_job(recurring_job)],
            backup_items,
            volumes_by_job,
            NOW - 24 * HOUR,
            24,
        )
        is not None
    )


def _verdict(problems: list[tuple[int, str]], **overrides) -> tuple[str, str, str]:
    """`build_verdict` over a quiet estate, with `overrides` for the fields a test is about."""
    quiet = {
        "backup_targets": ["default"],
        "disarmed_targets": [],
        "age_s": 0,
        "checked": 0,
        "recent_n": 0,
        "daily_backup_budget": 16,
        "suppressed": 0,
        "graced_new": 0,
        "graced_new_vols": [],
        "graced_seeded": 0,
        "graced_seeded_vols": [],
    }
    return logic.build_verdict(problems, **{**quiet, **overrides})


def test_build_verdict_is_up_with_no_problems_and_notes_disarmed_and_graced_state():
    status, msg, push_msg = _verdict(
        [],
        disarmed_targets=["r2"],
        suppressed=4,
        graced_new=1,
        graced_new_vols=["ns/new"],
        graced_seeded=2,
        graced_seeded_vols=["ns/a", "ns/b"],
    )
    assert status == "up"
    assert msg == push_msg
    assert "DISARMED: r2 (4 volume(s) not checked)" in msg
    assert "1 volume(s) awaiting their first scheduled backup" in msg
    assert "ns/new" in msg
    assert "2 volume(s) seeded but not yet in rotation" in msg


def test_build_verdict_ranks_the_pushed_message_and_keeps_the_full_one_in_msg():
    problems = [(3, "stale volumes"), (1, "target unavailable"), (2, "backup failed")]
    status, msg, push_msg = _verdict(problems)
    assert status == "down"
    assert msg == "stale volumes; target unavailable; backup failed"
    assert (
        push_msg
        == "target unavailable (+2 more: see journalctl -t longhorn-backup-health)"
    )


def test_build_verdict_flattens_a_multi_line_problem_onto_one_line():
    """A kubectl error carries its own newlines, and the wrapper reads ONE stdout line."""
    problems = [
        (
            1,
            "backup target default unavailable: The connection to the server "
            "127.0.0.1:6443 was refused\n - did you specify the right host or port?\n",
        ),
        (3, "stale volumes"),
    ]
    _, msg, push_msg = _verdict(problems)
    assert "\n" not in msg
    assert push_msg == (
        "backup target default unavailable: The connection to the server 127.0.0.1:6443 "
        "was refused - did you specify the right host or port? "
        "(+1 more: see journalctl -t longhorn-backup-health)"
    )


def test_rfc3339_to_epoch_rejects_a_stamp_with_no_offset():
    assert logic.rfc3339_to_epoch("2027-01-15") is None
    assert logic.rfc3339_to_epoch("2027-01-15T08:00:00") is None
