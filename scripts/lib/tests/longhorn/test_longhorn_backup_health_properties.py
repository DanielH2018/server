"""Check 4's first-run grace over every shard and every age of a volume in it.

Run: uv run pytest scripts/lib/tests/longhorn/test_longhorn_backup_health_properties.py
"""

from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from lib.longhorn_lib import longhorn_backup_health_logic as logic

HOUR_S = 3600
JOINED_S = int(datetime(2026, 12, 20, 12, 0, tzinfo=UTC).timestamp())
JOINED = "2026-12-20T12:00:00Z"


def _weekly_result(shard: int, age_s: int, coverage: list) -> logic.TierResult:
    result = logic.TierResult()
    logic.check_tier(
        result,
        [("pvc-1", JOINED, "ns/claim", "default", "")],
        coverage,
        198 * HOUR_S,
        f"weekly-d{shard}",
        f"weekly-backup-d{shard}",
        "03:00",
        str(shard),
        set(),
        JOINED_S + age_s,
    )
    return result


@given(st.integers(0, 6), st.integers(30 * HOUR_S, 14 * 24 * HOUR_S))
def test_a_weekly_volume_with_no_copy_is_never_graced_past_30_hours(shard, age_s):
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    result = _weekly_result(shard, age_s, [])
    assert (result.graced_new, result.graced_seeded) == (0, 0)
    assert result.uncovered == [
        f"ns/claim (weekly-d{shard}, no backup from weekly-backup-d{shard})"
    ]


@given(st.integers(0, 6), st.integers(0, 6 * HOUR_S))
def test_a_weekly_volume_with_no_copy_is_graced_while_the_seed_job_has_time(
    shard, age_s
):
    result = _weekly_result(shard, age_s, [])
    assert (result.graced_new, result.graced_new_vols) == (1, ["ns/claim"])
    assert result.uncovered == []
    # A volume with no backup never counts toward the covered total.
    assert result.checked == 0


@given(st.integers(0, 6), st.integers(0, 14 * 24 * HOUR_S))
def test_a_volume_with_another_jobs_copy_is_graced_until_its_shard_runs(shard, age_s):
    result = _weekly_result(shard, age_s, [("pvc-1", JOINED, "daily-backup")])
    first_run_s = logic.first_run_after(JOINED_S, "03:00", str(shard))
    waits = JOINED_S + age_s < first_run_s + logic.GRACE_SLACK_S
    assert result.graced_seeded == int(waits)
    assert bool(result.uncovered) is not waits
