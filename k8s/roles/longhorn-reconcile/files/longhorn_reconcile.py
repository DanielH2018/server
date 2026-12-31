#!/usr/bin/env python3
"""The `longhorn-reconcile` CronJob: hold each Longhorn volume's backup tier.

Longhorn reads a volume's backup schedule off its own Volume CR labels
(`recurring-job-group.longhorn.io/<group>`), and a PVC's StorageClass decides the group only at
provision time. A volume whose tier changes after it is bound cannot be moved by editing either,
so this job reconciles the label. It also holds each volume's `spec.backupTargetName`.

The tier lists in git and the claim's StorageClass decide each volume's group and target:

- A claim on the no-backup list, or of class `longhorn-nobackup`, goes to `no-backup`.
- A claim on the weekly list goes to its weekday shard, `weekly-backup-d<N>`, the shard its
  `containers_list` entry declares (0=Sunday).
- A claim on the `r2` list goes to the daily group, `default`, and to the `r2` backup target.
  A weekly or no-backup claim on `r2` returns to the `default` target, which is B2.
- A claim on no list keeps the group and the target its volume has, so a retired app's volume
  stays where it is. A volume with no group label at all gets `default`, so a new app is backed up
  before anything lists it.

The rule covers a volume whose claim is in the PVC list and is `longhorn` or `longhorn-nobackup`.
Every other volume keeps its labels and its target: one with no claim, one whose claim cannot be
read, and one of another class, such as a restore drill's or a hand recovery's `longhorn-static`.

A volume ends in one group. One that sits in a backed-up group and in `no-backup` keeps the
backed-up group, and of two backed-up groups the daily group wins, else the lowest shard.

Every volume the rule covers also gets the per-job label `recurring-job.longhorn.io/trim:
enabled`, which puts it in Longhorn's `trim` RecurringJob, and keeps it. Longhorn skips a
detached volume by itself. The job writes no `recurring-job-group.longhorn.io/trim` key.

Each changed volume takes ONE merge patch, labels and target together. A converged cluster
writes nothing.

A patch that moves a volume into another tier, a different set of group labels or another
backup target, also stamps the annotation `homelab/tier-since` with the time of the run.
`longhorn-backup-health` gives a volume with no backup from its tier's job a grace of that
tier's age limit. It counts the grace from the day the volume joined the tier, which is the later
of its creation and this stamp. A volume with no group label sits in `default`, so an explicit
`default` label is no move and stamps nothing.

It does not touch the CSI sidecar Deployments. Their memory request is the `longhorn` role's
`system-managed-csi-components-resource-limits` Setting, which longhorn-manager enforces and
which clears any request another writer sets.

Inputs: `/config/tiers.json` (the ConfigMap's `{"r2": [...], "weekly": {claim: shard}, "nobackup":
[...]}`, claims as `namespace/pvcName`) and the environment: `RECONCILE_NAMESPACE`, and
optionally `RECONCILE_TIERS_FILE`.

It talks to the API server with the pod's ServiceAccount token, and the API server's CA reaches
`urlopen` through `SSL_CERT_FILE`, which the CronJob sets. Every call goes through
`flux_job_kube`.

`--report-only` makes the reads and prints what a run WOULD change, with no write. It is the way
to check a change against a live cluster: run it with a read-only credential and expect no
`would patch` line on a converged cluster.

Exit 0 when every volume holds its desired state. Exit 1 when a read fails or a claim is on two
tier lists (both before any write), or a write fails. Exit 1 too when a claim listed for a backup
is `longhorn-nobackup`: its volume is left as it is, and every other volume is reconciled first.
`-h` and `--help` print this text.

Usage:

    python3 /config/longhorn_reconcile.py [--report-only]
"""

import argparse
import datetime
import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path

from flux_job_kube import Kube
from lib.longhorn_lib.longhorn_backups import (
    B2_TARGET,
    DEFAULT_GROUP,
    GROUP_LABEL_PREFIX,
    NO_BACKUP_GROUP,
    R2_TARGET,
    TIER_SINCE_ANNOTATION,
    WEEKLY_SHARDS,
    group_label,
    weekly_shard_group,
)

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
TIERS_FILE = "/config/tiers.json"

SHARDS = range(WEEKLY_SHARDS)
BACKUP_CLASS = "longhorn"
NO_BACKUP_CLASS = "longhorn-nobackup"
ENABLED = "enabled"

# A per-JOB label, never a `trim` group label: four readers treat every key under
# GROUP_LABEL_PREFIX as a backup tier.
TRIM_LABEL = "recurring-job.longhorn.io/trim"


class Failed(Exception):
    """A read or a write failed, or the tier input is unusable; the message says which."""


def _ok(status: int, body: dict, what: str) -> dict:
    if status != 200:
        raise Failed(f"{what} answered HTTP {status}: {body.get('message', '')}")
    return body


def load_tiers(path: str | Path) -> dict:
    """The tier document the ConfigMap carries, validated.

    Raises:
        Failed: The file is unreadable or is not `{"r2": list, "weekly": {claim: 0-6}, "nobackup": list}`,
            or one claim sits on two of the lists.
    """
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError) as err:
        raise Failed(f"tier file {path}: {err}") from err
    if not isinstance(doc, dict):
        raise Failed(f"tier file {path} is not a JSON object")
    r2, weekly, nobackup = doc.get("r2"), doc.get("weekly"), doc.get("nobackup")
    if not isinstance(r2, list) or not isinstance(nobackup, list):
        raise Failed("tier file: `r2` and `nobackup` must be lists")
    if not isinstance(weekly, dict):
        raise Failed("tier file: `weekly` must map a claim to its shard")
    for claim, shard in weekly.items():
        if isinstance(shard, bool) or not isinstance(shard, int) or shard not in SHARDS:
            raise Failed(f"tier file: {claim} declares shard {shard!r}, not 0-6")
    twice = sorted(
        (set(weekly) & set(nobackup)) | (set(r2) & (set(weekly) | set(nobackup)))
    )
    if twice:
        # DECIDED: refuse, rather than pick. A claim on two lists has no single
        # desired tier, and picking one here would hide a wrong `containers_list` entry.
        raise Failed(f"claim(s) on two tier lists: {twice}")
    return {
        "r2": set(r2),
        "weekly": weekly,
        "nobackup": set(nobackup),
    }


def claim_of(volume: dict) -> str:
    """`namespace/pvcName` of the PVC a Volume CR serves, or `/` when it serves none."""
    kubernetes = (volume.get("status") or {}).get("kubernetesStatus") or {}
    return f"{kubernetes.get('namespace', '')}/{kubernetes.get('pvcName', '')}"


def listed_group(claim: str, storage_class: str, tiers: Mapping) -> str | None:
    """The group the tier lists and the class name for `claim`, or None when neither names one."""
    if claim in tiers["nobackup"] or storage_class == NO_BACKUP_CLASS:
        return NO_BACKUP_GROUP
    if claim in tiers["weekly"]:
        return weekly_shard_group(tiers["weekly"][claim])
    return DEFAULT_GROUP if claim in tiers["r2"] else None


def covered(storage_class: str | None) -> bool:
    """Whether the rule covers a volume whose claim has `storage_class` (module docstring)."""
    return storage_class in (BACKUP_CLASS, NO_BACKUP_CLASS)


def desired_labels(
    labels: Mapping[str, str],
    claim: str,
    storage_class: str | None,
    tiers: Mapping,
) -> dict[str, str]:
    """`labels` after the rule (module docstring) for the volume serving `claim`.

    `storage_class` is the claim's, or None when the PVC list holds no such claim. Only the group
    labels and the trim label move. Every other label is returned as it was.
    """
    state = dict(labels)
    backed_up = [DEFAULT_GROUP, *(weekly_shard_group(s) for s in SHARDS)]
    if covered(storage_class):
        group = listed_group(claim, str(storage_class), tiers)
        if group is None and not any(
            k.startswith(GROUP_LABEL_PREFIX) and v == ENABLED for k, v in state.items()
        ):
            group = DEFAULT_GROUP
        if group is not None:
            for key in group_keys():
                state.pop(key, None)
            state[group_label(group)] = ENABLED
        state[TRIM_LABEL] = ENABLED
    # DECIDED: a volume in a backed-up group as well as `no-backup` keeps the backed-up group
    # alone. `no-backup` runs no RecurringJob, so dropping it stops no backup; keeping it would.
    held = [g for g in backed_up if state.get(group_label(g)) == ENABLED]
    if held:
        for group in (*held[1:], NO_BACKUP_GROUP):
            state.pop(group_label(group), None)
    return state


def target_of(volume: dict) -> str:
    """The `spec.backupTargetName` a Volume CR holds, or an empty string when it names none."""
    return str((volume.get("spec") or {}).get("backupTargetName") or "")


def desired_target(current: str, claim: str, tiers: Mapping) -> str | None:
    """The target to patch a listed claim's volume to, or None when it keeps its own.

    A claim on the `r2` list goes to `r2`. A weekly or no-backup claim on `r2` returns to
    `default`. Any other volume keeps what it has, a blank target included: sweeping a blank
    target onto `default` would patch every volume that holds one.
    """
    if claim in tiers["r2"]:
        return None if current == R2_TARGET else R2_TARGET
    listed = claim in tiers["weekly"] or claim in tiers["nobackup"]
    return B2_TARGET if listed and current == R2_TARGET else None


def group_keys() -> set[str]:
    """Every group label key this job writes or removes."""
    groups = [DEFAULT_GROUP, NO_BACKUP_GROUP, *(weekly_shard_group(s) for s in SHARDS)]
    return {group_label(group) for group in groups}


def label_keys() -> set[str]:
    """Every label key this job writes or removes: the group keys and the trim label."""
    return group_keys() | {TRIM_LABEL}


def groups_of(labels: Mapping[str, str]) -> frozenset[str]:
    """The group label keys this job owns that a volume sits in.

    A volume with no group label at all reads as `default`, the group Longhorn applies to a
    volume with none. One in only a group this job does not own, such as the retired flat
    `weekly-backup`, reads as none.
    """
    if any(
        k.startswith(GROUP_LABEL_PREFIX) and v == ENABLED for k, v in labels.items()
    ):
        return frozenset(k for k in group_keys() if labels.get(k) == ENABLED)
    return frozenset({group_label(DEFAULT_GROUP)})


def tier_of(labels: Mapping[str, str], target: str) -> tuple[frozenset[str], str]:
    """The tier a volume sits in: its groups (`groups_of`), and its backup target.

    A blank target reads as `default`, the B2 target.
    """
    return groups_of(labels), target or B2_TARGET


def stranded(classes: Mapping[str, str], tiers: Mapping) -> list[str]:
    """The claims listed for a backup whose live class is `longhorn-nobackup`, sorted."""
    return sorted(
        claim
        for claim in {*tiers["weekly"], *tiers["r2"]}
        if classes.get(claim) == NO_BACKUP_CLASS
    )


def plan(
    volumes: list[dict], classes: Mapping[str, str], tiers: Mapping, now: str
) -> list[dict]:
    """One merge patch per volume whose group labels or backup target must change, by name.

    Each entry is `{"name", "claim", "labels", "target", "tier_since"}`. `labels` maps a group
    label key to its new value, or to None to remove it, and is empty when only the target
    moves. `target` is the new `spec.backupTargetName`, or None when the volume keeps its own.
    `tier_since` is `now`, an RFC 3339 UTC time, when the patch moves the volume into another
    tier, and None otherwise. `classes` maps each live claim to its StorageClass. A `stranded`
    claim's volume gets no patch.
    """
    # DECIDED: leave it and fail the run at the end (`run`), rather than take the volume out of
    # its backup without a word or stop the other volumes' changes.
    skipped = stranded(classes, tiers)
    keys = label_keys()
    out = []
    for volume in sorted(volumes, key=lambda v: v["metadata"]["name"]):
        before = volume["metadata"].get("labels") or {}
        claim = claim_of(volume)
        if claim in skipped:
            continue
        storage_class = classes.get(claim)
        after = desired_labels(before, claim, storage_class, tiers)
        delta = {}
        for key in sorted(keys):
            if after.get(key) != before.get(key):
                delta[key] = after.get(key)
        target = (
            desired_target(target_of(volume), claim, tiers)
            if covered(storage_class)
            else None
        )
        moved = tier_of(before, target_of(volume)) != tier_of(
            after, target or target_of(volume)
        )
        if delta or target:
            out.append(
                {
                    "name": volume["metadata"]["name"],
                    "claim": claim,
                    "labels": delta,
                    "target": target,
                    "tier_since": now if moved else None,
                }
            )
    return out


def describe(change: dict) -> str:
    """One report line for a planned volume patch."""
    parts = [
        f"{key.removeprefix(GROUP_LABEL_PREFIX)}{'-' if value is None else '=' + value}"
        for key, value in change["labels"].items()
    ]
    if change["target"]:
        parts.append(f"backupTargetName={change['target']}")
    return f"volume {change['name']} ({change['claim']}): {' '.join(parts)}"


def classes_of(pvcs: list[dict]) -> dict[str, str]:
    """`namespace/name` of every PVC mapped to its StorageClass, or an empty string."""
    return {
        f"{(pvc.get('metadata') or {}).get('namespace', '')}/{(pvc.get('metadata') or {}).get('name', '')}": (
            (pvc.get("spec") or {}).get("storageClassName") or ""
        )
        for pvc in pvcs
    }


def reconcile_labels(
    kube: Kube,
    volumes_path: str,
    volumes: list[dict],
    classes: Mapping[str, str],
    tiers: Mapping,
    report_only: bool,
    now: str,
) -> list[str]:
    """Plan the tier changes, then write them. One report line per change.

    `now` is the RFC 3339 UTC time a tier move stamps.
    """
    changes = plan(volumes, classes, tiers, now)
    lines = []
    for change in changes:
        if not report_only:
            body: dict = {}
            metadata: dict = {}
            if change["labels"]:
                metadata["labels"] = change["labels"]
            if change["tier_since"]:
                metadata["annotations"] = {TIER_SINCE_ANNOTATION: change["tier_since"]}
            if metadata:
                body["metadata"] = metadata
            if change["target"]:
                body["spec"] = {"backupTargetName": change["target"]}
            status, answer = kube.call(
                "PATCH", f"{volumes_path}/{change['name']}", body
            )
            _ok(status, answer, f"patching volume {change['name']}")
        lines.append(("would patch " if report_only else "patched ") + describe(change))
    lines.append(
        f"{len(volumes)} volume(s) read, {len(changes)} volume change(s)"
        f"{' planned' if report_only else ''}"
    )
    return lines


def run(
    kube: Kube, env: Mapping[str, str], report_only: bool, now: str
) -> Iterator[str]:
    """The whole reconcile. Yields the report lines as each step makes them.

    Both list reads happen before the first write, so a failed read changes nothing.

    Raises:
        Failed: A read or a write failed, or the tier input is unusable. A `stranded` claim
            raises it too, after every other volume's change is written.
    """
    tiers = load_tiers(env.get("RECONCILE_TIERS_FILE", TIERS_FILE))
    namespace = env["RECONCILE_NAMESPACE"]
    volumes_path = f"/apis/longhorn.io/v1beta2/namespaces/{namespace}/volumes"
    volumes = _ok(*kube.call("GET", volumes_path), "listing volumes").get("items") or []
    pvcs = (
        _ok(*kube.call("GET", "/api/v1/persistentvolumeclaims"), "listing PVCs").get(
            "items"
        )
        or []
    )
    classes = classes_of(pvcs)
    yield from reconcile_labels(
        kube, volumes_path, volumes, classes, tiers, report_only, now
    )
    if wrong := stranded(classes, tiers):
        raise Failed(
            f"{', '.join(wrong)}: listed for a backup, but the claim's class is "
            f"{NO_BACKUP_CLASS}, so its volume was left as it is. Either take the claim off its "
            "backup list in k8s/services.yml, or recreate it on class "
            f"{BACKUP_CLASS} as docs/adr/background/longhorn-backup-tiering.md, *Moving "
            "`livesync-data` onto the weekly tier*, does"
        )


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    kube: Kube | None = None,
    now: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="read the cluster and print what a run would change, with no write",
    )
    args = parser.parse_args(argv)
    if kube is None:
        kube = Kube(API, Path(TOKEN_FILE).read_text().strip())
    try:
        for line in run(
            kube,
            os.environ if env is None else env,
            args.report_only,
            now or datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ):
            print(f"longhorn-reconcile: {line}")
    except Failed as err:
        print(f"longhorn-reconcile: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
