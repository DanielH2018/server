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

import datetime

import pytest

from lib.longhorn_lib import longhorn_backup_health_logic as logic
from lib.longhorn_lib import longhorn_backups
from lib.longhorn_lib.longhorn_objects import LonghornVolume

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


def _volume(
    group: str = "default",
    *,
    created: str = "2027-01-01T00:00:00Z",
    target: str = "default",
    tier_since: str = "",
) -> LonghornVolume:
    """One volume in `group`, bound to `ns/claim1`."""
    return LonghornVolume.from_item(
        {
            "metadata": {
                "name": "pvc-1",
                "creationTimestamp": created,
                "labels": {longhorn_backups.group_label(group): "enabled"},
                "annotations": {longhorn_backups.TIER_SINCE_ANNOTATION: tier_since},
            },
            "spec": {"backupTargetName": target},
            "status": {"kubernetesStatus": {"namespace": "ns", "pvcName": "claim1"}},
        }
    )


def _tier(
    coverage: list[tuple[str, str]],
    volume: LonghornVolume | None = None,
    *,
    disarmed: frozenset[str] = frozenset(),
    now: float = NOW,
) -> logic.TierResult:
    """Judge `volume`, an old daily one by default, against every tier.

    `coverage` is `(snapshotCreatedAt, RecurringJob)` per completed backup of `pvc-1`.
    """
    completed = [
        longhorn_backups.from_item(
            {
                "status": {
                    "volumeName": "pvc-1",
                    "state": "Completed",
                    "snapshotCreatedAt": at,
                    "labels": {"RecurringJob": job},
                }
            }
        )
        for at, job in coverage
    ]
    result = logic.TierResult()
    for tier in logic.backup_tiers(30 * HOUR, 198 * HOUR):
        logic.check_tier(
            result,
            tier,
            [volume or _volume()],
            completed,
            set(disarmed),
            now,
        )
    return result


def _hours_before_now(hours: float) -> str:
    return datetime.datetime.fromtimestamp(NOW - hours * HOUR, datetime.UTC).isoformat()


def test_coverage_is_clean_when_the_volume_has_a_fresh_tier_backup():
    result = _tier([(_hours_before_now(29), "daily-backup")])
    assert logic.uncovered_problem(result) is None
    assert result.checked == 1


def test_coverage_is_flagged_when_a_daily_copy_is_31_hours_old():
    result = _tier([(_hours_before_now(31), "daily-backup")])
    assert logic.uncovered_problem(result) == (
        3,
        "backed-up volumes stale or missing: ns/claim1 (daily, 31h)",
    )


def test_coverage_is_flagged_when_the_tiers_own_job_has_gone_stale():
    """Matching by volume alone would borrow the daily evidence and hide a dead tier."""
    result = _tier(
        [(_hours_before_now(2), "daily-backup")], _volume("weekly-backup-d0")
    )
    assert result.uncovered == [
        "ns/claim1 (weekly-d0, no backup from weekly-backup-d0)"
    ]


def test_coverage_suppresses_a_disarmed_targets_volume():
    result = _tier([], _volume(target="r2"), disarmed=frozenset({"r2"}))
    assert logic.uncovered_problem(result) is None
    assert result.suppressed == 1


@pytest.mark.parametrize(
    ("hours_since_move", "quiet"),
    [
        pytest.param(1, True, id="just-moved"),
        # The longhorn-seed job takes the first weekly copy once the daily one is 174h old.
        pytest.param(175, True, id="when-the-seed-is-due"),
        pytest.param(197, True, id="inside-the-weekly-limit"),
        pytest.param(199, False, id="past-the-weekly-limit"),
    ],
)
def test_a_move_from_daily_to_weekly_is_quiet_until_its_weekly_copy_is_due(
    hours_since_move, quiet
):
    """ADR 0007: a volume that moves tiers keeps its daily copies meanwhile."""
    volume = _volume("weekly-backup-d2", tier_since=_hours_before_now(hours_since_move))
    result = _tier([(_hours_before_now(hours_since_move + 2), "daily-backup")], volume)
    assert (logic.uncovered_problem(result) is None) is quiet
    assert result.graced_seeded_vols == (["ns/claim1"] if quiet else [])


@pytest.mark.parametrize(
    ("coverage", "hours_since_move", "uncovered"),
    [
        pytest.param(
            [("2027-01-10T03:30:00Z", "daily-backup")],
            1,
            [],
            id="returned-with-a-tier-backup-from-before-the-move-is-clean",
        ),
        pytest.param(
            [("2027-01-10T03:30:00Z", "daily-backup")],
            31,
            ["ns/claim1 (daily, 124h)"],
            id="not-backed-up-a-day-after-the-move-is-flagged",
        ),
        pytest.param(
            [("2027-01-10T00:00:00Z", "weekly-backup-d2")],
            None,
            ["ns/claim1 (daily, no backup from daily-backup)"],
            id="no-stamp-anchors-to-creation-and-is-flagged",
        ),
    ],
)
def test_coverage_grace_anchors_to_the_tier_since_stamp(
    coverage, hours_since_move, uncovered
):
    """A volume created long ago that joined the tier moments ago is graced like a new one."""
    since = "" if hours_since_move is None else _hours_before_now(hours_since_move)
    assert _tier(coverage, _volume(tier_since=since)).uncovered == uncovered


@pytest.mark.parametrize(
    "volumes",
    [
        pytest.param([], id="an-empty-volume-list"),
        pytest.param([_volume("no-backup")], id="no-volume-with-a-tier-label"),
    ],
)
def test_coverage_is_flagged_when_no_volume_is_in_a_backup_tier(volumes):
    result = logic.TierResult()
    for tier in logic.backup_tiers(30 * HOUR, 198 * HOUR):
        logic.check_tier(result, tier, volumes, [], set(), NOW)
    assert logic.uncovered_problem(result) == (
        1,
        "no volume is in a backup tier, so no backup is checked",
    )


def _verdict(problems: list[tuple[int, str]], **overrides) -> tuple[str, str, str]:
    """`build_verdict` over a quiet estate, with `overrides` for the fields a test is about."""
    quiet = {
        "backup_targets": ["default"],
        "disarmed_targets": [],
        "checked": 0,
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
