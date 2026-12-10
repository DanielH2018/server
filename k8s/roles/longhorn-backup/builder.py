"""longhorn-backup's manifests: the two backup targets, their credentials and the RecurringJobs."""

from lib.guard_jinja_env import ansible_bool
from renderer.builders.role import Context, Manifest
from renderer.template_filters.longhorn_groups import (
    longhorn_backup_name,
    weekly_backup_group,
)

NAMESPACE = "longhorn-system"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    r2_endpoint = f"{ctx['r2_account_id']}.r2.cloudflarestorage.com"
    return {
        "k3s-etcd-snapshot-s3-secret.yaml": [etcd_snapshot_secret(ctx, r2_endpoint)],
        "longhorn-b2-secret.yaml": [
            _credentials(
                "longhorn-b2",
                ctx["longhorn_b2_key_id"],
                ctx["longhorn_b2_application_key"],
                # The region is a plain variable, so this value holds no placeholder.
                f"https://s3.{ctx['k3s_longhorn_b2_region']}.backblazeb2.com",
            )
        ],
        "longhorn-backuptarget-default.yaml": [
            _target(
                "b2_target",
                ctx["k3s_longhorn_backup_armed"],
                f"s3://{ctx['k3s_longhorn_b2_bucket']}@{ctx['k3s_longhorn_b2_region']}"
                f"/{ctx['k3s_longhorn_backup_prefix']}",
                "longhorn-b2",
                ctx["k3s_longhorn_backupstore_poll_interval"],
            )
        ],
        # Armed apart from B2: `k3s_longhorn_backup_armed` is B2's incident lever, and
        # blanking one target must not blank the other. `secret_checks.py`'s
        # PLACEHOLDER_KIND_EXEMPT admits the `${r2_bucket}` placeholder in a BackupTarget.
        "longhorn-backuptarget-r2.yaml": [
            _target(
                "r2_target",
                ctx["k3s_longhorn_r2_armed"],
                f"s3://{ctx['r2_bucket']}@{ctx['k3s_longhorn_r2_region']}"
                f"/{ctx['k3s_longhorn_r2_backup_prefix']}",
                "longhorn-r2",
                ctx["k3s_longhorn_r2_poll_interval"],
            )
        ],
        "longhorn-r2-secret.yaml": [
            _credentials(
                "longhorn-r2",
                ctx["r2_access_key_id"],
                ctx["r2_secret_access_key"],
                f"https://{r2_endpoint}",
            )
        ],
        "longhorn-recurringjob.yaml": recurring_jobs(ctx),
    }


def _credentials(name: str, key_id: object, key: object, endpoint: str) -> Manifest:
    """A backup target's credential Secret, in the three fields Longhorn reads.

    `stringData`, so each secret stays the bare value Flux substitutes.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "type": "Opaque",
        "stringData": {
            "AWS_ACCESS_KEY_ID": key_id,
            "AWS_SECRET_ACCESS_KEY": key,
            "AWS_ENDPOINTS": endpoint,
        },
    }


def _target(
    name_key: str, armed: object, url: str, secret: str, poll_seconds: object
) -> Manifest:
    """A BackupTarget, declaring only the three fields the repo governs.

    Flux's apply therefore never takes a manager-written field. A disarmed target renders a
    blank URL, which Flux enforces: that is the incident lever for a transaction-cap spiral.
    """
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "BackupTarget",
        "metadata": {"name": longhorn_backup_name(name_key), "namespace": NAMESPACE},
        "spec": {
            "backupTargetURL": url if ansible_bool(armed) else "",
            "credentialSecret": secret,
            "pollInterval": f"{poll_seconds}s",
        },
    }


def etcd_snapshot_secret(ctx: Context, r2_endpoint: str) -> Manifest:
    """The Secret k3s reads its etcd snapshot upload settings from.

    k3s reads it from kube-system at each scheduled snapshot, so a missing Secret costs an
    upload, never a boot. It shares the bucket, endpoint and folder with the
    `etcd-snapshot-offbox` cron, so both write one `etcd-snapshots/offbox-*` prefix.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "k3s-etcd-snapshot-s3-config", "namespace": "kube-system"},
        "type": "etcd.k3s.cattle.io/s3-config-secret",
        "stringData": {
            "etcd-s3-endpoint": r2_endpoint,
            "etcd-s3-bucket": ctx["r2_bucket"],
            "etcd-s3-access-key": ctx["r2_access_key_id"],
            "etcd-s3-secret-key": ctx["r2_secret_access_key"],
            "etcd-s3-folder": "etcd-snapshots",
            # The R2 BackupTarget's region; the render test holds the two equal.
            "etcd-s3-region": ctx["k3s_longhorn_r2_region"],
        },
    }


def _job(name: str, cron: str, task: str, groups: list[str], retain: int) -> Manifest:
    return {
        "apiVersion": "longhorn.io/v1beta2",
        "kind": "RecurringJob",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {
            # Longhorn labels volumes by `spec.name` and rejects a job without it.
            "name": name,
            "cron": cron,
            "task": task,
            "groups": groups,
            "retain": retain,
            "concurrency": 1,
        },
    }


def recurring_jobs(ctx: Context) -> list[Manifest]:
    """The daily backup, the seven weekly shards and the trim."""
    weekly = [weekly_backup_group(shard) for shard in range(7)]
    return [
        # DECIDED: groups: [default], and no recurringJobSelector on the StorageClass; Longhorn already
        # assigns unlabelled volumes to default, and StorageClass parameters are immutable.
        # The group labels live on Volume CRs, not PVCs.
        _job(
            "daily-backup",
            ctx["k3s_longhorn_backup_cron"],
            "backup",
            ["default"],
            ctx["k3s_longhorn_backup_retain"],
        ),
        # Sharded by weekday because one Sunday batch blows both B2 2,500/day caps. An hour
        # after the daily run, so the two never overlap.
        *(
            _job(
                group,
                f"{ctx['k3s_longhorn_weekly_backup_minute_hour']} * * {shard}",
                "backup",
                [group],
                ctx["k3s_longhorn_weekly_backup_retain"],
            )
            for shard, group in enumerate(weekly)
        ),
        # A volume joins through the per-job label `recurring-job.longhorn.io/trim:
        # enabled`, which `longhorn-reconcile` sets.
        # DECIDED: groups: [] and never a `trim` group. Four readers treat every
        # `recurring-job-group.longhorn.io/` key on a Volume as a backup tier, so a `trim` group would put
        # a `no-backup` volume back into the restore drill's IN_BACKUP_GROUP set and would replace
        # `default` or the weekly shard as the reapers' owner, because `trim` sorts after both.
        # longhorn-manager v1.12.1 also runs a job for each volume labelled
        # `recurring-job.longhorn.io/<job>=enabled`, and no reader reads that per-job key.
        # A trim keeps nothing, so `retain` is unused and written for explicitness.
        _job("trim", ctx["k3s_longhorn_trim_cron"], "filesystem-trim", [], 0),
    ]
