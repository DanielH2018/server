#!/usr/bin/env python3
"""Check 13 of the backup heartbeat: a volume that failed its restore test and the retry must page.

The reader-side half, that a made-up failure in the stamp ConfigMap reaches the alert's series, is
`test_longhorn_restore_drill_stamps.py::test_reader_names_a_volume_that_failed_its_test_and_the_retry`.

Run: uv run pytest scripts/lib/tests/longhorn/test_longhorn_failed_restores.py
"""

from datetime import UTC, datetime

import pytest

from lib.longhorn_lib import longhorn_failed_restores_logic as logic
from lib.longhorn_lib.longhorn_backups import Backup
from lib.longhorn_lib.longhorn_restore_drill_stamps import DrillStamps

HOUR = 3600
DAY = 86400
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z, a Friday
LAST_PASS = NOW - 14 * DAY
WEEKLY = "weekly-backup-d2"
RETAINS = {"daily-backup": 3, WEEKLY: 2}
RUN_TIMES = {"daily-backup": "3:30", WEEKLY: "4:30"}


def _stamps(success: dict[str, int], failing: dict[str, int]) -> DrillStamps:
    return DrillStamps(
        where="cm",
        last_success=str(NOW),
        candidates=["notes", "other"],
        success={pvc: str(at) for pvc, at in success.items()},
        failing={pvc: float(at) for pvc, at in failing.items()},
    )


def _backup(taken_s: int, job: str = "daily-backup", volume: str = "pvc-1") -> Backup:
    created = datetime.fromtimestamp(taken_s, UTC).isoformat()
    return Backup("b", volume, created, "Completed", job, "", "")


def _named(stamps: DrillStamps) -> list[str]:
    return [
        volume.pvc
        for volume in logic.failed_restores(stamps, {}, [], {}, {}, float(NOW))
    ]


@pytest.mark.parametrize(
    ("success", "failing"),
    [
        pytest.param({"notes": LAST_PASS}, {}, id="one-failure-has-no-failing-stamp"),
        pytest.param(
            {"notes": LAST_PASS}, {"notes": NOW - HOUR}, id="the-retry-may-still-run"
        ),
        pytest.param(
            {"notes": NOW - HOUR}, {"notes": NOW - DAY}, id="passed-since-the-retry"
        ),
    ],
)
def test_a_volume_is_clean(success, failing):
    assert _named(_stamps(success, failing)) == []


@pytest.mark.parametrize(
    "success",
    [
        pytest.param({"notes": LAST_PASS}, id="failed-since-its-last-pass"),
        pytest.param({}, id="never-passed"),
    ],
)
def test_a_volume_that_failed_its_test_and_the_retry_is_flagged(success):
    assert _named(_stamps(success, {"notes": NOW - 2 * HOUR})) == ["notes"]


@pytest.mark.parametrize(
    ("completed", "days_left", "said"),
    [
        pytest.param(
            [_backup(LAST_PASS - HOUR), _backup(LAST_PASS + DAY)],
            1,
            "last tested copy kept 1d more",
            id="a-daily-copy-goes-on-the-second-run-from-now",
        ),
        pytest.param(
            [_backup(LAST_PASS - HOUR, WEEKLY)],
            10,
            "last tested copy kept 10d more",
            id="a-weekly-copy-outlives-one-more-run",
        ),
        pytest.param(
            [_backup(LAST_PASS - HOUR, WEEKLY), _backup(NOW - DAY, WEEKLY)],
            3,
            "last tested copy kept 3d more",
            id="a-hand-seeded-copy-uses-up-a-slot",
        ),
        pytest.param(
            [_backup(LAST_PASS + DAY), _backup(LAST_PASS - HOUR, volume="pvc-2")],
            0,
            "no tested copy is listed",
            id="only-untested-copies-are-left",
        ),
        pytest.param(
            [_backup(LAST_PASS - HOUR, job="")],
            None,
            "age of the last tested copy unknown",
            id="a-hand-made-copy-no-job-deletes",
        ),
    ],
)
def test_the_message_says_how_long_the_last_tested_copy_is_kept(
    completed, days_left, said
):
    stamps = _stamps({"notes": LAST_PASS}, {"notes": NOW - 2 * HOUR})
    failed = logic.failed_restores(
        stamps, {"notes": "pvc-1"}, completed, RETAINS, RUN_TIMES, float(NOW)
    )
    assert [volume.days_left for volume in failed] == [days_left]
    found = logic.problem(failed)
    assert found is not None and found[0] == 3
    assert found[1].startswith(
        f"volume(s) that failed the restore drill and its retry: notes ({said})"
    )
    # Only a volume with no listed copy is sent to the runbook's way of finding one.
    assert ("'A volume failed its restore test twice'" in found[1]) is (days_left == 0)
