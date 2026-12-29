#!/usr/bin/env python3
"""The `longhorn-reconcile` CronJob: hold each Longhorn volume's backup tier and the listed claims' snapshot limit.

Longhorn reads a volume's backup schedule off its own Volume CR labels
(`recurring-job-group.longhorn.io/<group>`), and a PVC's StorageClass decides the group only at
provision time. A volume that must LEAVE the daily set after it is bound cannot be moved by
editing either, so this job reconciles the label. It also holds each volume's
`spec.backupTargetName`.

What one run does, in this order, for each volume:

A volume with no group label sits in Longhorn's implicit `default`. For a claim on the weekly or
the no-backup list the steps read it as `default`; any other such volume stays in no group.

1. A volume in the daily group (`default`) or a weekly shard whose claim is on the no-backup
   list moves to `no-backup`.
2. A volume in `no-backup` whose claim is `longhorn`-class and off the no-backup list leaves
   it, for its shard when the claim is on the weekly list and for `default` when it is on
   neither list. The class is the intent: most no-backup volumes were excluded by
   `longhorn-nobackup` at creation and stay there, because sweeping them into the daily set
   would be the transaction blowup this job exists to prevent.
3. A volume in `default` whose claim is on the weekly list moves to its weekday shard,
   `weekly-backup-d<N>`, the shard its `containers_list` entry declares (0=Sunday).
4. A volume in a weekly shard group whose claim is off the weekly list returns to `default`.
   One whose claim declares another shard moves to that shard. A volume that ends in `default`
   or a shard also leaves `no-backup`.

The steps run against each volume's own labels, in that order. Then one more step sets the
backup target:

5. A volume whose claim is on the `r2` list and whose `spec.backupTargetName` is not `r2` moves
   to `r2`. A volume on `r2` whose claim is on no `r2` list returns to `default`, the B2 target.
   A volume whose target is blank, or any other name, and whose claim is not listed is left
   alone.

Then one more step sets the trim label:

6. A volume that is `attached` and has a Running ReplicaSet or StatefulSet workload gets the
   per-job label `recurring-job.longhorn.io/trim: enabled`, which puts it in Longhorn's `trim`
   RecurringJob. It loses the label when either condition stops holding. A volume that gains the
   label and sits in the daily tier also gets `recurring-job-group.longhorn.io/default`
   explicitly, because a volume with "a job of its own" no longer gets `default` from Longhorn.
   The step writes no other group key, and never a `recurring-job-group.longhorn.io/trim` one.
   Every run also prints `trim would-admit: <claims>`, the claims the rule admits.

The steps write ONE merge patch per changed volume: the net of them, labels and target
together.

Last, for each claim in `RECONCILE_SNAPSHOT_LIMIT_CLAIMS`, the run holds
`spec.snapshotMaxSize` of the claim's volume at twice its `spec.size`, in a patch of its own
(`hold_snapshot_limits`). It writes no other volume's limit.

A converged cluster writes nothing.

A patch that moves a volume into another tier, a different set of group labels or another
backup target, also stamps the annotation `homelab/tier-since` with the time of the run.
`longhorn-backup-health` grants a volume with no backup from its tier's job a grace until that
job's first run after the later of its creation and this stamp. A volume with no group label
sits in `default`, so the trim step's explicit `default` label is no move and stamps nothing.

It does not touch the CSI sidecar Deployments. Their memory request is the `longhorn` role's
`system-managed-csi-components-resource-limits` Setting, which longhorn-manager enforces and
which clears any request another writer sets.

Inputs: `/config/tiers.json` (the ConfigMap's `{"r2": [...], "weekly": {claim: shard}, "nobackup":
[...]}`, claims as `namespace/pvcName`) and the environment: `RECONCILE_NAMESPACE`, and
optionally `RECONCILE_TIERS_FILE` and `RECONCILE_SNAPSHOT_LIMIT_CLAIMS`, the space-separated
claims that have a snapshot limit.

It talks to the API server with the pod's ServiceAccount token, and the API server's CA reaches
`urlopen` through `SSL_CERT_FILE`, which the CronJob sets. Every call goes through
`flux_job_kube`.

`--report-only` makes the reads and prints what a run WOULD change, with no write. It is the way
to check a change against a live cluster: run it with a read-only credential and expect no
`would patch` line on a converged cluster.

Exit 0 when every volume holds its desired state. Exit 1 when a read fails (before any write), a
claim is on two tier lists, or a write fails. `-h` and `--help` print this text.

Usage:

    python3 /config/longhorn_reconcile.py [--report-only]
"""

import argparse
import datetime
import json
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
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
ENABLED = "enabled"

# A per-JOB label, never a `trim` group label: four readers treat every key under
# GROUP_LABEL_PREFIX as a backup tier.
TRIM_LABEL = "recurring-job.longhorn.io/trim"
# A CronJob's Job leaves its volume detached between runs, and the trim must not attach it.
TRIM_WORKLOAD_TYPES = ("ReplicaSet", "StatefulSet")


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
            or one claim sits on both the weekly and the no-backup list.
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
    both = sorted(set(weekly) & set(nobackup))
    if both:
        # DECIDED: refuse, rather than pick. A claim on both lists has no single
        # desired group, and picking one here would hide a wrong `containers_list` entry.
        raise Failed(f"claim(s) on both the weekly and the no-backup list: {both}")
    return {
        "r2": set(r2),
        "weekly": weekly,
        "nobackup": set(nobackup),
    }


def claim_of(volume: dict) -> str:
    """`namespace/pvcName` of the PVC a Volume CR serves, or `/` when it serves none."""
    kubernetes = (volume.get("status") or {}).get("kubernetesStatus") or {}
    return f"{kubernetes.get('namespace', '')}/{kubernetes.get('pvcName', '')}"


def desired_labels(
    labels: Mapping[str, str],
    claim: str,
    tiers: Mapping,
    class_claims: set[str],
    trim: bool = False,
) -> dict[str, str]:
    """`labels` after the reconcile steps (module docstring) for the volume serving `claim`.

    `trim` says whether the volume belongs in the trim job. Only the group labels and the trim
    label move. Every other label is returned as it was.
    """
    weekly, nobackup = tiers["weekly"], tiers["nobackup"]
    state = dict(labels)
    # A listed claim in no group is in Longhorn's implicit `default`, and leaves it like any other.
    if claim in weekly or claim in nobackup:
        state.update(dict.fromkeys(groups_of(state), ENABLED))

    def has(group: str) -> bool:
        return state.get(group_label(group)) == ENABLED

    def move(to: str, leaving: str) -> None:
        state[group_label(to)] = ENABLED
        state.pop(group_label(leaving), None)

    in_default = has(DEFAULT_GROUP)
    # 1. The daily group and the shards, minus the no-backup list.
    if claim in nobackup:
        for group in (DEFAULT_GROUP, *(weekly_shard_group(s) for s in SHARDS)):
            if has(group):
                move(NO_BACKUP_GROUP, group)
    # 2. Out of `no-backup`: the class asks for backups and the no-backup list does not
    # override it. The weekly list names the shard, and an unlisted claim is daily.
    if has(NO_BACKUP_GROUP) and claim in class_claims and claim not in nobackup:
        to = weekly_shard_group(weekly[claim]) if claim in weekly else DEFAULT_GROUP
        move(to, NO_BACKUP_GROUP)
    # 3. The daily group, minus the weekly list. `in_default` is the state before step 1.
    if in_default and claim in weekly:
        move(weekly_shard_group(weekly[claim]), DEFAULT_GROUP)
    # 4. Each shard's membership, in shard order.
    for shard in SHARDS:
        if not has(weekly_shard_group(shard)):
            continue
        if claim not in weekly:
            move(DEFAULT_GROUP, weekly_shard_group(shard))
        elif weekly[claim] != shard:
            move(weekly_shard_group(weekly[claim]), weekly_shard_group(shard))
    # DECIDED: a volume in a backed-up group as well as `no-backup` keeps the backed-up group
    # alone. `no-backup` runs no RecurringJob, so dropping it stops no backup; keeping it would.
    if any(
        has(group)
        for group in (DEFAULT_GROUP, *(weekly_shard_group(s) for s in SHARDS))
    ):
        state.pop(group_label(NO_BACKUP_GROUP), None)
    # A volume gaining the trim label in the daily tier is also put in `default`, so it keeps one
    # group label.
    if not trim:
        state.pop(TRIM_LABEL, None)
        return state
    state[TRIM_LABEL] = ENABLED
    other_groups = [NO_BACKUP_GROUP, *(weekly_shard_group(s) for s in SHARDS)]
    if (
        claim not in weekly
        and claim not in nobackup
        and not any(has(group) for group in other_groups)
    ):
        state[group_label(DEFAULT_GROUP)] = ENABLED
    return state


def trim_rule(volume: dict) -> bool:
    """The unbounded rule: the volume is attached and has a Running ReplicaSet or StatefulSet.

    A CronJob's Job, a Failed or Succeeded pod and a scaled-to-zero workload do not qualify, so
    the trim never attaches a volume that Longhorn keeps detached.
    """
    status = volume.get("status") or {}
    if status.get("state") != "attached":
        return False
    return any(
        workload.get("podStatus") == "Running"
        and workload.get("workloadType") in TRIM_WORKLOAD_TYPES
        for workload in (status.get("kubernetesStatus") or {}).get("workloadsStatus")
        or []
    )


def target_of(volume: dict) -> str:
    """The `spec.backupTargetName` a Volume CR holds, or an empty string when it names none."""
    return str((volume.get("spec") or {}).get("backupTargetName") or "")


def desired_target(current: str, claim: str, r2: set[str]) -> str | None:
    """The target to patch a volume to, or None when it is already where its claim belongs.

    A claim on the `r2` list goes to `r2`. A volume on `r2` whose claim is on no list returns
    to `default`. Any other volume keeps what it has, a blank target included: only these two
    cases change the routing, and sweeping a blank target onto `default` would patch every
    volume that holds one.
    """
    if claim in r2:
        return None if current == R2_TARGET else R2_TARGET
    return B2_TARGET if current == R2_TARGET else None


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


def plan(
    volumes: list[dict], class_claims: set[str], tiers: Mapping, now: str
) -> list[dict]:
    """One merge patch per volume whose group labels or backup target must change, by name.

    Each entry is `{"name", "claim", "labels", "target", "tier_since"}`. `labels` maps a group
    label key to its new value, or to None to remove it, and is empty when only the target
    moves. `target` is the new `spec.backupTargetName`, or None when the volume keeps its own.
    `tier_since` is `now`, an RFC 3339 UTC time, when the patch moves the volume into another
    tier, and None otherwise.
    """
    keys = label_keys()
    out = []
    for volume in sorted(volumes, key=lambda v: v["metadata"]["name"]):
        before = volume["metadata"].get("labels") or {}
        claim = claim_of(volume)
        after = desired_labels(before, claim, tiers, class_claims, trim_rule(volume))
        delta = {}
        for key in sorted(keys):
            if after.get(key) != before.get(key):
                delta[key] = after.get(key)
        target = desired_target(target_of(volume), claim, tiers["r2"])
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


def would_admit(volumes: list[dict]) -> str:
    """The `trim would-admit:` line: the claims the trim rule admits, sorted.

    The arm labels exactly this set, so the line records which volumes joined the trim job on
    this pass.
    """
    claims = sorted({claim_of(v) for v in volumes if trim_rule(v)})
    return "trim would-admit: " + (", ".join(claims) if claims else "none")


def class_claims_of(pvcs: list[dict]) -> set[str]:
    """`namespace/name` of every PVC whose StorageClass is `longhorn`, the one that asks for backups."""
    return {
        f"{(pvc.get('metadata') or {}).get('namespace', '')}/{(pvc.get('metadata') or {}).get('name', '')}"
        for pvc in pvcs
        if (pvc.get("spec") or {}).get("storageClassName") == "longhorn"
    }


def reconcile_labels(
    kube: Kube,
    volumes_path: str,
    volumes: list[dict],
    pvcs: list[dict],
    tiers: Mapping,
    report_only: bool,
    now: str,
) -> list[str]:
    """Plan the tier changes, then write them. One report line per change.

    `now` is the RFC 3339 UTC time a tier move stamps.
    """
    changes = plan(volumes, class_claims_of(pvcs), tiers, now)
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
    lines.append(would_admit(volumes))
    lines.append(
        f"{len(volumes)} volume(s) read, {len(changes)} volume change(s)"
        f"{' planned' if report_only else ''}"
    )
    return lines


def hold_snapshot_limits(
    kube: Kube,
    volumes_path: str,
    volumes: list[dict],
    pvcs: list[dict],
    claims: Sequence[str],
    report_only: bool,
) -> Iterator[str]:
    """Hold each claim's volume at a snapshot limit of twice its size. One report line per claim.

    Longhorn accepts `"0"`, unlimited, or at least twice `spec.size`, so this is the smallest
    legal limit. Longhorn's own webhook raises a set limit to the same value when a volume is
    expanded.

    The volume is the one the claim's `spec.volumeName` names. A claim that names no listed
    volume gets a line and no write. The patch is separate from the tier patch and follows
    every one of them, so a limit Longhorn refuses blocks no tier change.

    DECIDED: the hourly job sets the limit, and jellyfin has no Job of its own for it (operator,
    2026-12-29). A rebuilt claim's volume is unlimited until the next run, up to an hour, which
    is harmless because the limit is loose.

    Raises:
        Failed: Longhorn refused a limit.
    """
    bound = {
        f"{pvc['metadata']['namespace']}/{pvc['metadata']['name']}": (
            pvc.get("spec") or {}
        ).get("volumeName")
        for pvc in pvcs
    }
    by_name = {volume["metadata"]["name"]: volume for volume in volumes}
    for claim in claims:
        name = bound.get(claim)
        if name not in by_name:
            yield f"snapshot limit: no volume is bound to {claim}, nothing set"
            continue
        spec = by_name[name]["spec"]
        want = str(2 * int(spec["size"]))
        if str(spec.get("snapshotMaxSize")) == want:
            yield f"snapshot limit: volume {name} ({claim}) holds {want}"
            continue
        if not report_only:
            status, answer = kube.call(
                "PATCH", f"{volumes_path}/{name}", {"spec": {"snapshotMaxSize": want}}
            )
            _ok(status, answer, f"setting the snapshot limit of volume {name}")
        verb = "would patch" if report_only else "patched"
        yield f"{verb} volume {name} ({claim}): snapshotMaxSize={want}"


def run(
    kube: Kube, env: Mapping[str, str], report_only: bool, now: str
) -> Iterator[str]:
    """The whole reconcile. Yields the report lines as each step makes them.

    Both list reads happen before the first write, so a failed read changes nothing. The tier
    lines come first, so a refused snapshot limit still prints what the tier step wrote.

    Raises:
        Failed: A read or a write failed, or the tier input is unusable.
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
    yield from reconcile_labels(
        kube, volumes_path, volumes, pvcs, tiers, report_only, now
    )
    claims = env.get("RECONCILE_SNAPSHOT_LIMIT_CLAIMS", "").split()
    yield from hold_snapshot_limits(
        kube, volumes_path, volumes, pvcs, claims, report_only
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
