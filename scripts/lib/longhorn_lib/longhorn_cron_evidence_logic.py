"""Checks 9 and 10 of the Longhorn backup-plane heartbeat: the filesystem trim's evidence.

Same contract as longhorn_backup_health_logic.py: stdlib only, every clock reading and every
read injected, no cluster needed to test it.

Check 9 reads what the job SAID. Check 10 reads whether it ran at all. They are
separate arms because silence and a bad verdict are different faults with different fixes.

The trim is Longhorn's `trim` RecurringJob. The arms read the CronJob Longhorn creates for it,
that CronJob's newest Job, and the Job's pod log. The pod log is the evidence, because
longhorn-manager logs a per-volume failure and can still finish the Job as succeeded.

Rank 4 throughout, where `_fetch_text` uses rank 1 for a failed kubectl read. That asymmetry is
deliberate: a failed backup-plane read means the backups are unreadable, while everything here
is the evidence plane. A trim that reclaimed nothing is real and not urgent, so it must not
displace a stale backup from the push slot.
"""

import re

from lib.k8s_conditions import NO_CONDITION, ConditionStatus, parse_conditions

from .longhorn_backups import rfc3339_to_epoch

# ── the trim: Longhorn's `trim` RecurringJob ────────────────────────────────────────────────

# The RecurringJob's name. Longhorn names the CronJob after it and labels the CronJob, its Jobs
# and their pods `recurring-job.longhorn.io=<name>`, and names the pod's container after it.
TRIM_JOB = "trim"
TRIM_JOB_LABEL = "recurring-job.longhorn.io"
# Read in the Longhorn namespace. `--ignore-not-found` makes an absent CronJob rc 0 with empty
# output, so every non-zero exit is a read that failed.
TRIM_CRONJOB_GET_ARGS = (
    "get",
    "cronjobs.batch",
    TRIM_JOB,
    "--ignore-not-found",
    "-o",
    "json",
)

# The per-volume failure lines in longhorn-manager v1.13.0's `app/recurringjob/volume.go`:
# `startJob`'s warning, `startVolumeJob`'s two errors, and the error `doRecurringFilesystemTrim`
# wraps. Matched as written. A healthy run's first line is `Failed to create Longhorn manager API
# client, retrying`, so a looser match on "Failed" would read every run as a failure.
_TRIM_FAILURE_RE = re.compile(
    r"Failed to run volume job|Failed to run recurring job for volume"
    r"|Failed to initialize job for volume|failed to complete filesystem-trim"
)
# Where each failure line names its volume: the volume job's logger field `volumeName=`, the
# `volume=` field `startJob` adds, or the message text `... for volume <vol>` and `... for <vol>`.
_TRIM_VOLUME_RE = re.compile(
    r"\bvolume(?:Name)?=\"?([\w.-]+)|for volume ([\w.-]+)|filesystem-trim for ([\w.-]+)"
)
# `[pod/<pod>/<container>] ...`, the prefix `kubectl logs --prefix` writes.
_LOG_PREFIX_RE = re.compile(r"^\[pod/(?P<pod>[^/\]]+)/(?P<container>[^\]]+)\] ")

# The slack a run gets past one period of the CronJob's schedule before check 10 calls it
# stopped. The same 2h the B2 arm's 26h window gives its daily cron.
_TRIM_SLACK_S = 2 * 3600


def schedule_period_s(schedule: str) -> int | None:
    """Seconds between two runs of a `MINUTE HOUR * * *` or `MINUTE HOUR * * DOW` schedule.

    Returns None for any other shape, such as a list or a step in a field: check 10 then says it
    cannot judge the cadence rather than guess one.
    """
    fields = schedule.split()
    if len(fields) != 5 or not all(f.isdigit() for f in fields[:2]):
        return None
    if fields[2:] == ["*", "*", "*"]:
        return 86400
    if fields[2:4] == ["*", "*"] and fields[4].isdigit():
        return 7 * 86400
    return None


def _created(item: dict) -> float | None:
    return rfc3339_to_epoch(
        str((item.get("metadata") or {}).get("creationTimestamp") or "")
    )


def newest_trim_job(job_items: list[dict]) -> dict | None:
    """The newest Job the trim CronJob created, by creationTimestamp, or None when there is none."""
    jobs = [
        item
        for item in job_items
        if ((item.get("metadata") or {}).get("labels") or {}).get(TRIM_JOB_LABEL)
        == TRIM_JOB
    ]
    if not jobs:
        return None
    return max(jobs, key=lambda item: _created(item) or 0.0)


def _job_failed(item: dict) -> bool:
    failed = parse_conditions(item).get("Failed", NO_CONDITION)
    return failed.status is ConditionStatus.TRUE


def trim_failures(pod_log: str, job_name: str | None) -> list[str]:
    """The volumes, or failure lines where no volume is named, the trim's last run failed on.

    Reads only the `trim` container, and only the pods of `job_name` when one is given: a failed
    Job's pod can outlive it beside a newer, clean run.
    """
    failures: dict[str, None] = {}
    for line in pod_log.splitlines():
        prefix = _LOG_PREFIX_RE.match(line)
        if not prefix or prefix["container"] != TRIM_JOB:
            continue
        if job_name and not prefix["pod"].startswith(job_name + "-"):
            continue
        if not _TRIM_FAILURE_RE.search(line):
            continue
        volume = _TRIM_VOLUME_RE.search(line)
        key = next(filter(None, volume.groups())) if volume else line[:120]
        failures[key.strip('"')] = None
    return list(failures)


def _trim_liveness(
    cronjob: dict, newest: dict | None, now_s: float
) -> tuple[int, str] | None:
    """Check 10's trim arm: whether the CronJob still starts a Job as often as its schedule says."""
    spec = cronjob.get("spec") or {}
    schedule = str(spec.get("schedule") or "")
    if spec.get("suspend"):
        return (4, f"the {TRIM_JOB} CronJob is suspended, so no filesystem trim runs")
    period_s = schedule_period_s(schedule)
    if period_s is None:
        return (
            4,
            f"the {TRIM_JOB} CronJob's schedule {schedule!r} is not a daily or weekly cron, "
            "so whether it still runs cannot be judged",
        )
    allowed_s = period_s + _TRIM_SLACK_S
    status = cronjob.get("status") or {}
    last_s = rfc3339_to_epoch(str(status.get("lastScheduleTime") or ""))
    if last_s is None and newest is not None:
        last_s = _created(newest)
    if last_s is None:
        created_s = _created(cronjob)
        if created_s is not None and now_s - created_s < allowed_s:
            return None
        return (4, f"the {TRIM_JOB} CronJob ({schedule}) has never started a Job")
    if now_s - last_s > allowed_s:
        return (
            4,
            f"the {TRIM_JOB} CronJob ({schedule}) last started a Job "
            f"{int((now_s - last_s) / 3600)}h ago — it has stopped running",
        )
    return None


def check_trim(
    cronjob: dict | None,
    job_items: list[dict] | None,
    pod_log: str | None,
    now_s: float,
) -> list[tuple[int, str]]:
    """Checks 9 and 10 for Longhorn's `trim` RecurringJob.

    Args:
        cronjob: the CronJob `TRIM_CRONJOB_GET_ARGS` returned, or None when it does not exist.
        job_items: `.items` of every Job in the Longhorn namespace, or None when that read failed.
        pod_log: `kubectl logs -l recurring-job.longhorn.io --prefix` output, or None when that
            read failed.
        now_s: the epoch every age is measured from.

    A failed read of the Jobs or the pod log skips the arm that needs it, because the caller has
    already reported that read as a problem of its own.
    """
    if cronjob is None:
        return [
            (
                4,
                f"the {TRIM_JOB} RecurringJob has no CronJob, so Longhorn schedules no "
                "filesystem trim",
            )
        ]
    if job_items is None:
        return []
    problems: list[tuple[int, str]] = []
    newest = newest_trim_job(job_items)
    liveness = _trim_liveness(cronjob, newest, now_s)
    if liveness:
        problems.append(liveness)
    name = ((newest or {}).get("metadata") or {}).get("name")
    if newest is not None and _job_failed(newest):
        problems.append(
            (
                4,
                f"the {TRIM_JOB} Job {name} failed — see its pod log in longhorn-system",
            )
        )
    if pod_log is not None:
        failed = trim_failures(pod_log, name)
        if failed:
            problems.append(
                (
                    4,
                    f"the {TRIM_JOB} job failed on {len(failed)} volume(s) on its last run — "
                    "freed blocks are still being backed up: " + ", ".join(failed[:5]),
                )
            )
    return problems
