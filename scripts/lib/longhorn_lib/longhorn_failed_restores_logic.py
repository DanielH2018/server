"""Check 13 of the Longhorn backup-plane heartbeat: a volume that failed its restore test twice.

The restore drill re-drills a failed volume once, on its next run. Check 7 sees only that some
volume passed, and check 8 names a failing volume once its coverage window ends, weeks later.
This check names the volume when the retry has failed too, and says how many days the newest copy
that passed a test is still kept.

Kept apart from longhorn_backup_health_logic.py. Same contract:
stdlib only, every input injected, no cluster needed to test it.
"""

import math
from dataclasses import dataclass

from . import longhorn_backups as backups
from .longhorn_backups import rfc3339_to_epoch
from .longhorn_restore_drill_stamps import DrillStamps

DAY_S = 86400

# The longest one drill run lasts: its Job's deadline plus its termination grace. A retry younger
# than this may still pass, so it is not judged.
# tests/longhorn/test_longhorn_restore_drill_deadline.py holds it to the role's two keys.
DRILL_RUN_MAX_S = 3900


@dataclass(frozen=True)
class FailedRestore:
    """A volume whose newest backup failed its restore test and the retry.

    `days_left` is the days until the newest copy that passed a test is deleted: 0 when no such
    copy is left, None when the run could not work it out.
    """

    pvc: str
    days_left: int | None

    def __str__(self) -> str:
        if self.days_left is None:
            return f"{self.pvc} (age of the last tested copy unknown)"
        if self.days_left == 0:
            return f"{self.pvc} (no tested copy left)"
        return f"{self.pvc} (last tested copy kept {self.days_left}d more)"


def _job_period_s(job: str) -> int | None:
    if job == backups.DAILY_JOB:
        return DAY_S
    if job.startswith(backups.WEEKLY_SHARD_PREFIX):
        return 7 * DAY_S
    return None


def _days_left(
    copies: list[backups.Backup],
    passed_s: int,
    retains: dict[str, int],
    now_s: float,
) -> int | None:
    """Days until the one of `copies` the drill last passed on is deleted.

    See FailedRestore.days_left for the two values that are not a count.

    The drill restores the newest completed copy, so the copy it passed on is the newest one
    taken by then. Its job deletes it once `retain` newer copies exist, which is `retain` periods
    after it was taken. A missed backup only keeps it longer.
    """
    tested = [
        (taken_s, copy.job)
        for copy in copies
        if (taken_s := rfc3339_to_epoch(copy.created)) is not None
        and taken_s <= passed_s
    ]
    if not tested:
        return 0
    taken_s, job = max(tested)
    period_s, retain = _job_period_s(job), retains.get(job)
    if period_s is None or not retain:
        return None
    return max(1, math.ceil((taken_s + retain * period_s - now_s) / DAY_S))


def failed_restores(
    stamps: DrillStamps,
    volumes: dict[str, str],
    completed: list[backups.Backup],
    retains: dict[str, int],
    now_s: float,
) -> list[FailedRestore]:
    """Each candidate that failed its test and the retry, and has not passed one since.

    A volume leaves the list only through its own `success.<pvc>`, or by leaving the drill's
    candidates, which the oversize, no-PVC and tier checks report.

    Args:
      stamps: the drill's state. `failing` holds the first retry since a volume's last pass.
      volumes: PVC name -> Longhorn volume name. The copies are matched by volume, because a
        hand-seeded backup records no PVC. A PVC missing from it is still named, and only its
        days are unknown.
      completed: every completed backup.
      retains: each RecurringJob's `spec.retain`.
      now_s: the epoch the run judges from.
    """
    failed = []
    for pvc in stamps.candidates:
        failing_s = stamps.failing.get(pvc, 0)
        success = stamps.success.get(pvc, "")
        passed_s = int(success) if success.isdecimal() else 0
        if failing_s <= passed_s or now_s - failing_s <= DRILL_RUN_MAX_S:
            continue
        days = None
        if pvc in volumes:
            copies = [copy for copy in completed if copy.volume == volumes[pvc]]
            days = _days_left(copies, passed_s, retains, now_s)
        failed.append(FailedRestore(pvc, days))
    return failed


def problem(failed: list[FailedRestore]) -> tuple[int, str] | None:
    """The check's (rank, message), or None when no volume failed. Same rank as check 8."""
    if not failed:
        return None
    return (
        3,
        "volume(s) that failed the restore drill and its retry: "
        + ", ".join(str(volume) for volume in failed),
    )
