"""Check 13 of the Longhorn backup-plane heartbeat: a volume that failed its restore test twice.

The restore drill re-drills a failed volume once, on its next run. Check 7 sees only that some
volume passed, and check 8 names a failing volume once its coverage window ends, weeks later.
This check names the volume when the retry has failed too, and says how many days the newest copy
that passed a test is still kept.

Kept apart from longhorn_backup_health_logic.py. Same contract:
stdlib only, every input injected, no cluster needed to test it.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from . import longhorn_backups as backups
from .longhorn_backup_health_logic import first_run_after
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

    `days_left` is the whole days until the newest copy that passed a test is deleted, and 1 on
    its last day. It is 0 when no such copy is listed, and None when the run could not work it out.
    """

    pvc: str
    days_left: int | None

    def __str__(self) -> str:
        if self.days_left is None:
            return f"{self.pvc} (age of the last tested copy unknown)"
        if self.days_left == 0:
            return f"{self.pvc} (no tested copy is listed)"
        return f"{self.pvc} (last tested copy kept {self.days_left}d more)"


def _days_left(
    copies: list[backups.Backup],
    passed_s: int,
    retains: Mapping[str, int],
    run_times: Mapping[str, str | None],
    now_s: float,
) -> int | None:
    """Days until the one of `copies` the drill last passed on is deleted.

    See FailedRestore.days_left for the two values that are not a count.

    The drill restores the newest completed copy, so the copy it passed on is the newest one
    taken by then. Its job deletes it on the run that makes `retain` newer copies of that job.
    The newer copies are counted, not derived from the copy's age, because a hand-seeded backup
    carries the job's label and uses up a slot.
    """
    dated = [(rfc3339_to_epoch(copy.created) or 0.0, copy.job) for copy in copies]
    tested = [(taken_s, job) for taken_s, job in dated if 0 < taken_s <= passed_s]
    if not tested:
        return 0
    tested_s, job = max(tested)
    if job == backups.DAILY_JOB:
        dow, period_s = "*", DAY_S
    elif job.startswith(backups.WEEKLY_SHARD_PREFIX):
        dow, period_s = job.removeprefix(backups.WEEKLY_SHARD_PREFIX), 7 * DAY_S
    else:
        return None
    next_run_s, retain = (
        first_run_after(now_s, run_times.get(job), dow),
        retains.get(job),
    )
    if not next_run_s or not retain:
        return None
    newer = sum(taken_s > tested_s and by == job for taken_s, by in dated)
    runs_after_next = max(retain - newer - 1, 0)
    left_s = next_run_s + runs_after_next * period_s - now_s
    return max(int(left_s // DAY_S), 1)


def failed_restores(
    stamps: DrillStamps,
    volumes: Mapping[str, str],
    completed: list[backups.Backup],
    retains: Mapping[str, int],
    run_times: Mapping[str, str | None],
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
      run_times: each RecurringJob's `H:MM` run time, as `cluster_state.run_times` gives it.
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
            days = _days_left(copies, passed_s, retains, run_times, now_s)
        failed.append(FailedRestore(pvc, days))
    return failed


def metric_lines(failed: list[FailedRestore]) -> list[str]:
    """The textfile lines LonghornRestoreTestFailed names the volume and its days from."""
    if not failed:
        return []
    name = "homelab_restore_failed_days_left"
    return [
        f"# HELP {name} Whole days until the newest copy that passed a restore test is deleted, "
        "per volume that failed its test and the retry. 0: none is left. -1: unknown.",
        f"# TYPE {name} gauge",
        *(
            f'{name}{{check="longhorn-backup-health",volume="{volume.pvc}"}} '
            f"{-1 if volume.days_left is None else volume.days_left}"
            for volume in failed
        ),
    ]


def problem(failed: list[FailedRestore]) -> tuple[int, str] | None:
    """The check's (rank, message), or None when no volume failed. Same rank as check 8."""
    if not failed:
        return None
    message = "volume(s) that failed the restore drill and its retry: " + ", ".join(
        str(volume) for volume in failed
    )
    if any(volume.days_left == 0 for volume in failed):
        message += (
            " — see 'A volume failed its restore test twice' in "
            "docs/recovery/longhorn-disaster-recovery.md"
        )
    return 3, message
