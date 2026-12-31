"""Properties of check 4's grace for a volume with no backup from its tier's job.

Run: uv run pytest scripts/lib/tests/longhorn/test_longhorn_backup_health_properties.py
"""

from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from lib.longhorn_lib import longhorn_backup_health_logic as logic
from lib.longhorn_lib import longhorn_backups
from lib.longhorn_lib.longhorn_objects import LonghornVolume

HOUR_S = 3600
WEEKLY_MAX_AGE_S = 198 * HOUR_S
JOINED_S = int(datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp())
JOINED = "2026-12-20T12:00:00Z"


def _weekly_result(shard: int, age_s: int, copy_job: str | None) -> logic.TierResult:
    """A volume that joined weekly shard `shard` `age_s` ago, with `copy_job`'s backup of then."""
    group = longhorn_backups.weekly_shard_group(shard)
    volume = LonghornVolume.from_item(
        {
            "metadata": {
                "name": "pvc-1",
                "creationTimestamp": JOINED,
                "labels": {longhorn_backups.group_label(group): "enabled"},
            },
            "status": {"kubernetesStatus": {"namespace": "ns", "pvcName": "claim"}},
        }
    )
    completed = [
        longhorn_backups.from_item(
            {
                "status": {
                    "volumeName": "pvc-1",
                    "state": "Completed",
                    "snapshotCreatedAt": JOINED,
                    "labels": {"RecurringJob": job},
                }
            }
        )
        for job in ([copy_job] if copy_job else [])
    ]
    result = logic.TierResult()
    for tier in logic.backup_tiers(30 * HOUR_S, WEEKLY_MAX_AGE_S):
        logic.check_tier(result, tier, [volume], completed, set(), JOINED_S + age_s)
    return result


@given(st.integers(0, 6), st.integers(30 * HOUR_S, 14 * 24 * HOUR_S))
def test_a_weekly_volume_with_no_copy_is_never_graced_past_30_hours(shard, age_s):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    result = _weekly_result(shard, age_s, None)
    assert (result.graced_new, result.graced_seeded) == (0, 0)
    assert result.uncovered == [
        f"ns/claim (weekly-d{shard}, no backup from weekly-backup-d{shard})"
    ]


@given(st.integers(0, 6), st.integers(0, 30 * HOUR_S - 1))
def test_a_weekly_volume_with_no_copy_is_graced_while_the_seed_job_has_time(
    shard, age_s
):
    result = _weekly_result(shard, age_s, None)
    assert (result.graced_new, result.graced_new_vols) == (1, ["ns/claim"])
    assert result.uncovered == []
    # A volume with no backup never counts toward the covered total.
    assert result.checked == 0


@given(st.integers(0, 6), st.integers(0, 14 * 24 * HOUR_S))
def test_a_volume_with_another_jobs_copy_is_graced_for_the_weekly_limit(shard, age_s):
    result = _weekly_result(shard, age_s, "daily-backup")
    waits = age_s < WEEKLY_MAX_AGE_S
    assert result.graced_seeded == int(waits)
    assert bool(result.uncovered) is not waits
