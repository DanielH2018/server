#!/usr/bin/env python3
"""The `longhorn-seed` CronJob: give each new weekly-shard volume its first off-site backup now.

A weekly shard's RecurringJob runs on one weekday, so a volume that joins a shard can wait up to
seven days for its first backup. Until then its only copies are its Longhorn replicas, while
`longhorn-backup-health` reads up and lists it as awaiting its first scheduled backup. This job
closes that window. It takes one seed backup of such a volume, labelled with the shard's
RecurringJob, so the health check counts it as the job's own and the job's retain prunes it.

What one run does:

1. Lists the Volume, Backup, Snapshot, BackupTarget and RecurringJob CRs in `longhorn-system`.
2. Picks each volume whose only group label is a weekly shard, `weekly-backup-d<N>`, and that
   no Backup CR names, other than one in state Error. A Backup still uploading counts, so a run
   never seeds a volume twice. A volume moved from the daily tier already has an off-site copy
   and is skipped. A volume whose backups all ended in Error is picked after every volume that
   has not been tried.
3. Holds a picked volume back, and prints why, when no RecurringJob lists its shard, when its
   backup target is disarmed or unavailable, when its seed Snapshot from an earlier run is not
   ready, or when a cap is reached: SEEDS_PER_RUN this run, or SEEDS_PER_DAY seed Backups
   created in the last 24 hours. A Snapshot that never readies therefore fails one run and
   then holds only its own volume.
4. For each seed, creates the Snapshot `seed-<volume uuid>`, waits for it to be ready, and
   creates the Backup of the same name. A retry adds the time its last failed Backup was
   created to the name, so every run that retries that failure uses one name. It does not wait for the upload: the next run sees the
   Backup CR, and `longhorn-backup-health` reads whether it completed.

A Snapshot or Backup that already exists under the seed's name is taken as created, so a run
that overlaps another, or follows one that stopped between the two creates, finishes the seed
rather than failing.

The CRs come from `seed_backup.py`, the module `scripts/backup/seed_volume_backup.py` builds
the operator's seeds with, shipped beside this script.

It talks to the API server with the pod's ServiceAccount token, and the API server's CA reaches
`urlopen` through `SSL_CERT_FILE`, which the CronJob sets. Every connection goes through
`flux_job_connect`.

Exit 0 when every picked volume was seeded or held back. A held volume does not fail the run,
because the gate Job runs this script too. `longhorn-backup-health` reports the volume once it
has gone NO_COPY_GRACE_S without a backup. Exit 1 when a read or a create fails,
or a seed's Snapshot is not ready in time; a later run retries it. `-h` and `--help` print this
text.

Usage:

    python3 /config/longhorn_seed.py
"""

import argparse
import datetime
import json
import sys
import time
import urllib.error
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from flux_job_connect import Request, open_url
from seed_backup import (
    LONGHORN_NAMESPACE,
    backup_manifest,
    owning_job,
    seed_name,
    snapshot_manifest,
)

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
LONGHORN = f"/apis/longhorn.io/v1beta2/namespaces/{LONGHORN_NAMESPACE}"
# The seconds each API call may take. `open_url` retries a refused connect on top.
CALL_TIMEOUT = 10

# Contract with the cluster, held equal to longhorn_backups.py by tests/test_longhorn_seed.py.
LABEL_PREFIX = "recurring-job-group.longhorn.io/"
WEEKLY_SHARD_PREFIX = "weekly-backup-d"
B2_TARGET = "default"
SEED_PREFIX = "seed-"

# One seed per run bounds the run to one Snapshot wait, inside the gate Kustomization's timeout.
SEEDS_PER_RUN = 1
# Each seed is one backup against the B2 budget of 16 a day, shared with every RecurringJob.
SEEDS_PER_DAY = 4
DAY_S = 24 * 3600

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
                key.removeprefix(LABEL_PREFIX)
                for key, value in labels.items()
                if key.startswith(LABEL_PREFIX) and value == "enabled"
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
        created_s: `.metadata.creationTimestamp` as epoch seconds, None when unreadable.
        failed: whether `.status.state` is `Error`, which Longhorn does not retry.
    """

    name: str
    volumes: frozenset[str]
    created_s: float | None
    failed: bool

    @classmethod
    def from_item(cls, item: Mapping) -> "BackupCR":
        metadata = item.get("metadata") or {}
        status = item.get("status") or {}
        names = {
            status.get("volumeName"),
            (metadata.get("labels") or {}).get("backup-volume"),
        }
        return cls(
            name=str(metadata.get("name") or ""),
            volumes=frozenset(str(n) for n in names if n),
            created_s=_epoch(metadata.get("creationTimestamp")),
            failed=status.get("state") == "Error",
        )


def _epoch(stamp: object) -> float | None:
    if not isinstance(stamp, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def ready(snapshot: Mapping) -> bool:
    """Whether Longhorn reports a Snapshot CR ready to back up."""
    return (snapshot.get("status") or {}).get("readyToUse") is True


def unready_seed_snapshots(items: list[dict]) -> set[str]:
    """The names of the seed Snapshots that exist and are not ready."""
    return {
        name
        for item in items
        if (name := str((item.get("metadata") or {}).get("name") or "")).startswith(
            SEED_PREFIX
        )
        and not ready(item)
    }


def armed_targets(items: list[dict]) -> set[str]:
    """The BackupTargets with a URL that Longhorn reports available."""
    return {
        str((item.get("metadata") or {}).get("name") or "")
        for item in items
        if str((item.get("spec") or {}).get("backupTargetURL") or "").strip()
        and (item.get("status") or {}).get("available") is True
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


def free_seed_name(
    volume: str, failed: list[BackupCR], taken: set[str], now_s: float
) -> str:
    """The name of the next seed of `volume`, which no Backup CR in `taken` holds.

    A create on a taken name answers 409, which `_create` reads as created, so the run would
    report a failed Backup as a new seed. The name depends on the Backup CRs and not on the
    clock, so overlapping runs that retry one failure agree on it.
    """
    at_s = max((b.created_s for b in failed if b.created_s is not None), default=now_s)
    at = datetime.datetime.fromtimestamp(at_s, datetime.UTC)
    name = seed_name(volume, len(failed), at)
    while name in taken:
        at += datetime.timedelta(seconds=1)
        name = seed_name(volume, 1, at)
    return name


def plan(
    volumes: list[Volume],
    backups: list[BackupCR],
    armed: set[str],
    unready: set[str],
    jobs: list[dict],
    now_s: float,
) -> Plan:
    """Pick the weekly-shard volumes with no Backup CR but failed ones, and decide which to seed.

    Volumes with the fewest failed Backups go first, so one whose backups keep failing takes
    no run's slot from a volume that has not been tried. A volume whose seed Snapshot an earlier run created and Longhorn has not readied is held,
    so one volume that cannot be snapshotted does not stop the rest being seeded.
    """
    backed_up = {name for b in backups if not b.failed for name in b.volumes}
    failures = {
        volume.name: [b for b in backups if b.failed and volume.name in b.volumes]
        for volume in volumes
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
    for volume in sorted(volumes, key=lambda v: (len(failures[v.name]), v.name)):
        shards = [g for g in volume.groups if g.startswith(WEEKLY_SHARD_PREFIX)]
        if not shards or not volume.name or volume.name in backed_up:
            continue
        if len(volume.groups) > 1:
            result.hold(
                "more than one group label, so its tier is ambiguous", volume.claim
            )
            continue
        job = owning_job(jobs, shards[0])
        name = free_seed_name(volume.name, failures[volume.name], taken, now_s)
        if job is None:
            result.hold("no RecurringJob lists its shard", volume.claim)
        elif volume.target not in armed:
            result.hold("its backup target is disarmed or unavailable", volume.claim)
        elif name in unready:
            result.hold(
                "its seed snapshot from an earlier run is not ready", volume.claim
            )
        elif seeded_today + len(result.seeds) >= SEEDS_PER_DAY:
            result.hold(f"{SEEDS_PER_DAY} seeds already started in 24h", volume.claim)
        elif len(result.seeds) >= SEEDS_PER_RUN:
            result.hold("waits for the next run", volume.claim)
        else:
            result.seeds.append(
                SeedPlan(volume.claim, volume.name, name, job, volume.target)
            )
    return result


class Kube:
    """The API server, as one JSON call per method.

    Attributes:
        base: The API server's URL.
        token: The ServiceAccount token sent as a bearer credential.
        opener: Opens a `Request`; `open_url` unless a test passes its own.
    """

    def __init__(self, base: str, token: str, opener: Callable = open_url) -> None:
        self.base = base
        self.token = token
        self.opener = opener

    def call(
        self, method: str, path: str, body: Mapping | None = None
    ) -> tuple[int, dict]:
        """`method` on `path`; the HTTP status and the parsed body, an error status included."""
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener(request, timeout=CALL_TIMEOUT) as response:
                return response.status, _parse(response.read())
        except urllib.error.HTTPError as err:
            with err:
                return err.code, _parse(err.read())


def _parse(raw: bytes) -> dict:
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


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
    unready = unready_seed_snapshots(_items(kube, "snapshots"))
    jobs = _items(kube, "recurringjobs")
    result = plan(volumes, backups, armed, unready, jobs, now.timestamp())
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
