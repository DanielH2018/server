"""The Snapshot and Backup CRs that give one Longhorn volume its first backup, defined once.

Two callers seed a volume: the operator's `scripts/backup/seed_volume_backup.py`, and the
`longhorn-seed` CronJob, which seeds each new weekly-shard volume. Both build the same two CRs
here, so the labels that make a seed count as its tier job's own backup cannot drift apart.

WHERE IT RUNS. The CLI imports it as `renderer.job_files.seed_backup` from the checkout. The
`longhorn-seed` role's ConfigMap ships this file beside the job script, which imports it as
`seed_backup`. Standard library only: the Job image is `python:3.15-alpine`.

Typical usage example:

    job = owning_job(recurring_jobs, "weekly-backup-d3")
    name = seed_name(volume, existing=0, at=datetime.now(timezone.utc))
    snapshot = snapshot_manifest(name, volume, job)
"""

from datetime import datetime

LONGHORN_NAMESPACE = "longhorn-system"
# The `seeded-by` label on a seed's Snapshot and Backup, which marks it as a seed rather than
# a run of its job.
SEEDED_BY = "seed_volume_backup.py"


def owning_job(jobs: list[dict], group: str) -> str | None:
    """The RecurringJob whose first group is `group`, or None when no job lists it.

    Read from the CRs, because the daily tier's group is `default` and its job `daily-backup`.
    """
    names = sorted(
        job["metadata"]["name"]
        for job in jobs
        if ((job.get("spec") or {}).get("groups") or [None])[0] == group
    )
    return names[0] if names else None


def seed_name(volume: str, existing: int, at: datetime) -> str:
    """The seed's Snapshot and Backup name.

    A seed of a volume that has `existing` Backup CRs is stamped with `at`, because a create on
    the fixed name would adopt an earlier seed's Backup and report it as the new recovery point.
    """
    name = f"seed-{volume.removeprefix('pvc-')}"
    return f"{name}-{at.strftime('%Y%m%d%H%M%S')}" if existing else name


def snapshot_manifest(name: str, volume: str, job: str) -> dict:
    """The Snapshot. `RecurringJob` is what lets that job's cleanup delete it."""
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "Snapshot",
        "metadata": {"name": name, "namespace": LONGHORN_NAMESPACE},
        "spec": {
            "volume": volume,
            "createSnapshot": True,
            "labels": {"RecurringJob": job, "seeded-by": SEEDED_BY},
        },
    }


def backup_manifest(name: str, volume: str, target: str, job: str) -> dict:
    """The Backup. Without its two metadata labels it reconciles against the default target."""
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "Backup",
        "metadata": {
            "name": name,
            "namespace": LONGHORN_NAMESPACE,
            "labels": {"backup-target": target, "backup-volume": volume},
        },
        "spec": {
            "snapshotName": name,
            "labels": {"RecurringJob": job, "seeded-by": SEEDED_BY},
        },
    }
