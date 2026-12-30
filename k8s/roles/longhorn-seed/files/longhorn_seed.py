#!/usr/bin/env python3
"""The `longhorn-seed` CronJob: back up each weekly-shard volume that is due, without waiting.

A weekly shard's RecurringJob runs on one weekday and never repeats a run. A new volume would
wait up to seven days for its first off-site copy. A volume whose backup failed, or that the job
skipped, would wait seven more. This job closes both windows. It takes one seed backup of such a
volume, labelled with the shard's RecurringJob, so the health check counts it as the job's own and
the job's retain prunes it.

What one run does:

1. Lists the Volume, Backup, Snapshot, BackupTarget and RecurringJob CRs in `longhorn-system`.
2. Picks each volume whose only group label is a weekly shard, `weekly-backup-d<N>`, and that is
   due. A volume is due when no Backup CR outside state Error names it, or when the newest such
   one is older than REPEAT_AFTER_S. A Backup still uploading counts, so a run never seeds a
   volume twice, and so does a daily backup of a volume moved to the weekly tier. A detached
   volume is picked too, because Longhorn attaches it for the snapshot. Volumes with fewer
   failed Backups since their last good one go first, then the longest without one.
3. Holds a picked volume back, and prints why, when no RecurringJob lists its shard, when its
   backup target is disarmed or unavailable, when a backup to that target ended in Error on the
   same UTC day, when a seed Snapshot of the volume is not ready, when a Backup already holds
   the name, or when a cap is reached: SEEDS_PER_RUN this run, or SEEDS_PER_DAY seed Backups
   created in the last 24 hours. A Snapshot that never readies therefore fails one run and then
   holds only its own volume.
4. For each seed, creates the Snapshot `seed-<volume uuid>-<UTC day>`, waits for it to be ready,
   and creates the Backup of the same name. It does not wait for the upload: the next run sees the
   Backup CR, and `longhorn-backup-health` reads whether it completed.

A Snapshot or Backup that already exists under the seed's name is taken as created, so a run
that overlaps another, or follows one that stopped between the two creates on the same day,
finishes the seed rather than failing.

It talks to the API server with the pod's ServiceAccount token, and the API server's CA reaches
`urlopen` through `SSL_CERT_FILE`, which the CronJob sets. Every call goes through
`flux_job_kube`.

Exit 0 when every picked volume was seeded or held back. A held volume does not fail the run,
because the gate Job runs this script too. `longhorn-backup-health` reports the volume once it
has gone too long without a backup. Exit 1 when a read or a create fails, or a seed's Snapshot
is not ready in time; a later run retries it. `-h` and `--help` print this text.

Usage:

    python3 /config/longhorn_seed.py
"""

import argparse
import datetime
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from flux_job_kube import Kube
from lib.longhorn_lib.longhorn_backups import (
    B2_TARGET,
    GROUP_LABEL_PREFIX,
    WEEKLY_SHARD_PREFIX,
    rfc3339_to_epoch,
)

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
LONGHORN_NAMESPACE = "longhorn-system"
LONGHORN = f"/apis/longhorn.io/v1beta2/namespaces/{LONGHORN_NAMESPACE}"

SEED_PREFIX = "seed-"
# The `seeded-by` label on a seed's Snapshot and Backup, which marks it as a seed rather than
# a run of its job.
SEEDED_BY = "longhorn-seed"

# One seed per run bounds the run to one Snapshot wait, inside the gate Kustomization's timeout.
SEEDS_PER_RUN = 1
# Each seed is one backup against B2's daily caps, shared with every RecurringJob.
SEEDS_PER_DAY = 4
DAY_S = 24 * 3600
# A week between two runs of a shard, plus six hours for the run to reach the volume.
REPEAT_AFTER_S = 7 * DAY_S + 6 * 3600

SNAPSHOT_POLLS = 24
SNAPSHOT_DELAY_S = 10


class Failed(Exception):
    """A read or a create failed, or a seed's Snapshot never became ready."""


@dataclass(frozen=True)
class Volume:
    """One Longhorn Volume CR, as this job reads it.

    Attributes:
        name: `.metadata.name`.
        claim: `namespace/pvcName` from `.status.kubernetesStatus`, `/` when it serves none.
        groups: the recurring-job groups its labels put it in.
        target: `.spec.backupTargetName`, B2's target when blank.
    """

    name: str
    claim: str
    groups: frozenset[str]
    target: str

    @classmethod
    def from_item(cls, item: Mapping) -> "Volume":
        metadata = item.get("metadata") or {}
        kubernetes = (item.get("status") or {}).get("kubernetesStatus") or {}
        labels = metadata.get("labels") or {}
        return cls(
            name=str(metadata.get("name") or ""),
            claim=f"{kubernetes.get('namespace') or ''}/{kubernetes.get('pvcName') or ''}",
            groups=frozenset(
                key.removeprefix(GROUP_LABEL_PREFIX)
                for key, value in labels.items()
                if key.startswith(GROUP_LABEL_PREFIX) and value == "enabled"
            ),
            target=str((item.get("spec") or {}).get("backupTargetName") or B2_TARGET),
        )


@dataclass(frozen=True)
class BackupCR:
    """One Backup CR, as this job reads it.

    Attributes:
        name: `.metadata.name`.
        volumes: the volume names it carries: `.status.volumeName`, and the `backup-volume`
            label a Backup has from its creation, before Longhorn writes its status.
        target: the `backup-target` label, B2's target when absent.
        created_s: `.metadata.creationTimestamp` as epoch seconds, None when unreadable.
        taken_s: when its data was read: `.status.snapshotCreatedAt`, else `created_s`. A CR
            Longhorn synced back from the backupstore is created long after its data.
        failed: whether `.status.state` is `Error`, which Longhorn does not retry.
    """

    name: str
    volumes: frozenset[str]
    target: str
    created_s: float | None
    taken_s: float | None
    failed: bool

    @classmethod
    def from_item(cls, item: Mapping) -> "BackupCR":
        metadata = item.get("metadata") or {}
        status = item.get("status") or {}
        labels = metadata.get("labels") or {}
        names = {status.get("volumeName"), labels.get("backup-volume")}
        created_s = rfc3339_to_epoch(str(metadata.get("creationTimestamp") or ""))
        snapshot_s = rfc3339_to_epoch(str(status.get("snapshotCreatedAt") or ""))
        return cls(
            name=str(metadata.get("name") or ""),
            volumes=frozenset(str(n) for n in names if n),
            target=str(labels.get("backup-target") or B2_TARGET),
            created_s=created_s,
            taken_s=created_s if snapshot_s is None else snapshot_s,
            failed=status.get("state") == "Error",
        )


def ready(snapshot: Mapping) -> bool:
    """Whether Longhorn reports a Snapshot CR ready to back up."""
    return (snapshot.get("status") or {}).get("readyToUse") is True


def stuck_volumes(items: list[dict]) -> set[str]:
    """The volumes with a seed Snapshot that is not ready.

    A Snapshot marked removed also reads not ready. It is a pruned one Longhorn has not purged
    yet, not a stuck one.
    """
    return {
        str((item.get("spec") or {}).get("volume") or "")
        for item in items
        if str((item.get("metadata") or {}).get("name") or "").startswith(SEED_PREFIX)
        and not ready(item)
        and (item.get("status") or {}).get("markRemoved") is not True
    }


def armed_targets(items: list[dict]) -> set[str]:
    """The BackupTargets with a URL that Longhorn reports available."""
    return {
        str((item.get("metadata") or {}).get("name") or "")
        for item in items
        if str((item.get("spec") or {}).get("backupTargetURL") or "").strip()
        and (item.get("status") or {}).get("available") is True
    }


def owning_job(jobs: list[dict], group: str) -> str | None:
    """The RecurringJob whose first group is `group`, or None when no job lists it."""
    names = sorted(
        job["metadata"]["name"]
        for job in jobs
        if ((job.get("spec") or {}).get("groups") or [None])[0] == group
    )
    return names[0] if names else None


def seed_name(volume: str, now_s: float) -> str:
    """The seed's Snapshot and Backup name: the volume and the UTC day.

    A create on a taken name answers 409, which `_create` reads as created. A name without the
    day could belong to an old Snapshot, and the run would upload old data as a new backup.
    Overlapping runs on one day agree on the name.
    """
    day = datetime.datetime.fromtimestamp(now_s, datetime.UTC).strftime("%Y%m%d")
    return f"{SEED_PREFIX}{volume.removeprefix('pvc-')}-{day}"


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


@dataclass(frozen=True)
class SeedPlan:
    """One volume to seed.

    Attributes:
        claim: the PVC it serves, `namespace/pvcName`.
        volume: the Longhorn volume.
        name: the seed Snapshot's and Backup's name.
        job: the shard's RecurringJob, whose label the seed carries.
        target: the BackupTarget it backs up to.
    """

    claim: str
    volume: str
    name: str
    job: str
    target: str


@dataclass
class Plan:
    """What a run does: the seeds, and each held volume's claim under its reason."""

    seeds: list[SeedPlan] = field(default_factory=list)
    held: dict[str, list[str]] = field(default_factory=dict)

    def hold(self, reason: str, claim: str) -> None:
        self.held.setdefault(reason, []).append(claim)


def plan(
    volumes: list[Volume],
    backups: list[BackupCR],
    armed: set[str],
    stuck: set[str],
    jobs: list[dict],
    now_s: float,
) -> Plan:
    """Pick the weekly-shard volumes that are due, and decide which to seed now.

    A volume whose backups keep failing sorts after one that has not failed since its last good
    backup, so it takes no run's slot from that one.
    """
    newest: dict[str, float] = {}
    for backup in backups:
        if backup.failed:
            continue
        taken_s = now_s if backup.taken_s is None else backup.taken_s
        for name in backup.volumes:
            newest[name] = max(taken_s, newest.get(name, taken_s))
    failures = {
        volume.name: sum(
            1
            for b in backups
            if b.failed
            and volume.name in b.volumes
            and (b.created_s is None or b.created_s > newest.get(volume.name, 0))
        )
        for volume in volumes
    }
    failed_today = {
        b.target
        for b in backups
        if b.failed
        and b.created_s is not None
        and b.created_s // DAY_S == now_s // DAY_S
    }
    seeded_today = sum(
        1
        for backup in backups
        if backup.name.startswith(SEED_PREFIX)
        and backup.created_s is not None
        and now_s - backup.created_s < DAY_S
    )
    taken = {b.name for b in backups}
    result = Plan()
    for volume in sorted(
        volumes, key=lambda v: (failures[v.name], newest.get(v.name, 0), v.name)
    ):
        shards = [g for g in volume.groups if g.startswith(WEEKLY_SHARD_PREFIX)]
        fresh = volume.name in newest and now_s - newest[volume.name] <= REPEAT_AFTER_S
        if not shards or not volume.name or fresh:
            continue
        if len(volume.groups) > 1:
            result.hold(
                "more than one group label, so its tier is ambiguous", volume.claim
            )
            continue
        job = owning_job(jobs, shards[0])
        name = seed_name(volume.name, now_s)
        if job is None:
            result.hold("no RecurringJob lists its shard", volume.claim)
        elif volume.target not in armed:
            result.hold("its backup target is disarmed or unavailable", volume.claim)
        elif volume.target in failed_today:
            result.hold(
                "a backup to its target ended in Error today (UTC)", volume.claim
            )
        elif volume.name in stuck:
            result.hold(
                "its seed snapshot from an earlier run is not ready", volume.claim
            )
        elif name in taken:
            result.hold("a Backup already holds today's seed name", volume.claim)
        elif seeded_today + len(result.seeds) >= SEEDS_PER_DAY:
            result.hold(f"{SEEDS_PER_DAY} seeds already started in 24h", volume.claim)
        elif len(result.seeds) >= SEEDS_PER_RUN:
            result.hold("waits for the next run", volume.claim)
        else:
            result.seeds.append(
                SeedPlan(volume.claim, volume.name, name, job, volume.target)
            )
    return result


def _items(kube: Kube, resource: str) -> list[dict]:
    status, body = kube.call("GET", f"{LONGHORN}/{resource}")
    if status != 200:
        raise Failed(f"listing {resource} returned {status}: {body.get('message', '')}")
    return list(body.get("items") or [])


def _create(kube: Kube, resource: str, manifest: dict) -> None:
    """Create `manifest`; one that already exists under its name counts as created."""
    status, body = kube.call("POST", f"{LONGHORN}/{resource}", manifest)
    if status not in (200, 201, 409):
        raise Failed(
            f"creating {resource} {manifest['metadata']['name']} returned {status}: "
            f"{body.get('message', '')}"
        )


def seed(kube: Kube, chosen: SeedPlan, sleep: Callable) -> str:
    """Create the seed's Snapshot, wait until it is ready, then create its Backup."""
    name = chosen.name
    _create(kube, "snapshots", snapshot_manifest(name, chosen.volume, chosen.job))
    for _ in range(SNAPSHOT_POLLS):
        status, body = kube.call("GET", f"{LONGHORN}/snapshots/{name}")
        if status == 200 and ready(body):
            break
        sleep(SNAPSHOT_DELAY_S)
    else:
        raise Failed(
            f"snapshot {name} of {chosen.claim} was not ready after "
            f"{SNAPSHOT_POLLS * SNAPSHOT_DELAY_S}s; no Backup was requested"
        )
    _create(
        kube, "backups", backup_manifest(name, chosen.volume, chosen.target, chosen.job)
    )
    return (
        f"seeded {chosen.claim} ({chosen.volume}) as {name}, job {chosen.job}, "
        f"target {chosen.target}"
    )


def run(kube: Kube, now: datetime.datetime, sleep: Callable = time.sleep) -> list[str]:
    """One run: read, plan, seed. Returns the lines to print."""
    volumes = [Volume.from_item(item) for item in _items(kube, "volumes")]
    backups = [BackupCR.from_item(item) for item in _items(kube, "backups")]
    armed = armed_targets(_items(kube, "backuptargets"))
    stuck = stuck_volumes(_items(kube, "snapshots"))
    jobs = _items(kube, "recurringjobs")
    result = plan(volumes, backups, armed, stuck, jobs, now.timestamp())
    held = sum(len(claims) for claims in result.held.values())
    lines = [f"{len(result.seeds)} to seed, {held} held, {len(volumes)} volumes read"]
    lines += [
        f"held, {reason}: {', '.join(claims)}" for reason, claims in result.held.items()
    ]
    lines += [seed(kube, chosen, sleep) for chosen in result.seeds]
    return lines


def main(
    argv: list[str] | None = None,
    kube: Kube | None = None,
    now: datetime.datetime | None = None,
    sleep: Callable = time.sleep,
) -> int:
    argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0]).parse_args(
        argv
    )
    if kube is None:
        kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    try:
        lines = run(kube, now or datetime.datetime.now(datetime.UTC), sleep)
    except Failed as err:
        print(f"longhorn-seed: {err}", file=sys.stderr)
        return 1
    for line in lines:
        print(f"longhorn-seed: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
