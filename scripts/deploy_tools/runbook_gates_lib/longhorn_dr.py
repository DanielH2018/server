"""Run the stop conditions of `docs/recovery/longhorn-disaster-recovery.md` in order, exit code naming the first failure.

The recovery procedure's one ordering rule with teeth is step 4: restore the volumes BEFORE the root Kustomization,
because Flux would first provision fresh, empty PVCs under the very names the backups would have restored into.
Steps 2 and 3 are what make step 4 possible at all. Each is a verdict over what the rebuilt cluster answered,
the runner stops at the first failure, and the exit code is the gate number (the shape `k3s_upgrade.py`
sets). Run it on the rebuilt cluster after bring-up and before the first restore.

The gates, in the order the runbook gives them:

  1. Each store was read since the rebuild. Both targets, `default` and `r2`, are required by
     name: the daily-tier volumes restore only from `r2`, so a B2-only bring-up leaves them with
     nothing to restore from. Each must be armed, marked available, last read under an hour ago
     and hold at least one `BackupVolume`. The poll interval is 0, so after the one sync a new
     target makes by itself nothing reads a store until a sync is forced.
  2. No backed-up volume has already been provisioned empty. For each `BackupVolume`, the
     PVC it was taken from (its `KubernetesStatus` label) must not be bound to a live volume
     that was not created from a backup. A live cluster fails this gate on every volume —
     which is correct, because this runbook is for a cluster that has lost them.

     After an etcd-first restore the gate also refuses, for a different reason. The snapshot
     carries Longhorn's `Volume` CRs, so each PVC comes back bound to its ORIGINAL volume, with
     no `fromBackup`. The gate tells that volume apart by name: it is the `BackupVolume`'s
     `spec.volumeName`, where Flux would have provisioned a new `pvc-<uid>`. That volume's
     data survives if one of its replicas did, on daniel-server's disk for one. A restore under
     its name needs it gone first. The delete takes that copy, the PV and the PVC too, so the
     runbook's *Does daniel-server hold a usable copy?* and *Restoring a volume under its own
     name* own the order. No drill has run this path.

Every cluster read goes through `lib.kubectl` with the cluster named `prod`. The B2
transaction cap is not scriptable from here: a cap denial surfaces as `cannot find volume.cfg
in backupstore`, and the runbook's step 3 says what to do when you see it.

Exit codes:
  0      every gate passed
  1..2   the first gate that failed, by its number above
  69     the cluster could not be asked (no kubectl, no readable kubeconfig, wrong cluster,
         or a list that returned nothing parseable)

Usage:
    uv run python scripts/deploy_tools/runbook_gates.py longhorn-dr
"""

import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TextIO


from deploy_tools.runbook_gates_lib import gate_runner
from deploy_tools.runbook_gates_lib.gate_runner import (
    LONGHORN_NS,
    TARGETS_ARGS,
    VOLUMES_ARGS,
    Gate,
    cluster_items,
)
from lib.k8s_objects import K8sObject
from lib.longhorn_lib.longhorn_objects import BackupTarget, LonghornVolume
from lib.kubectl import DEFAULT_TOOLS, Tools

# The backup target names, shared with the backup-health cron; it imports host_lib.
from lib import host_modules

from lib.longhorn_lib import longhorn_backups

RUNBOOK = "docs/recovery/longhorn-disaster-recovery.md"

# The oldest a target's last read may be.
SYNC_MAX_AGE_S = 3600

BACKUP_VOLUMES_ARGS = (
    "-n",
    LONGHORN_NS,
    "get",
    "backupvolumes.longhorn.io",
    "-o",
    "json",
)


@dataclass(frozen=True)
class BackupVolume:
    """One `backupvolumes.longhorn.io` object.

    Attributes:
        name: `.metadata.name`.
        target: `.spec.backupTargetName`, the backup target that holds it.
        volume: `.spec.volumeName`, the volume its backups were taken of.
        pvc: `(namespace, pvcName)` from the `KubernetesStatus` label Longhorn writes, or None
            when it names no PVC. A volume never bound to a PVC has no name to collide with.
    """

    name: str
    target: str
    volume: str
    pvc: tuple[str, str] | None

    @classmethod
    def from_item(cls, item: Mapping) -> BackupVolume:
        """One entry of `kubectl get backupvolumes.longhorn.io -o json`'s `.items`."""
        obj = K8sObject.from_item(item)
        namespace, claim = longhorn_backups.recorded_pvc(obj.status.get("labels") or {})
        return cls(
            name=obj.name,
            target=str(obj.spec.get("backupTargetName") or ""),
            volume=str(obj.spec.get("volumeName") or ""),
            pvc=(namespace, claim) if namespace and claim else None,
        )


def unread_targets(
    targets: Sequence[BackupTarget],
    backup_volumes: Sequence[BackupVolume],
    now: float,
) -> list[str]:
    """Why each of `default` and `r2` has not been read since the rebuild, or nothing."""
    seen = {target.name: target for target in targets}
    held = {backup_volume.target for backup_volume in backup_volumes}
    force = f"force a sync, step 3 of {RUNBOOK}"
    found = []
    for name in (longhorn_backups.B2_TARGET, longhorn_backups.R2_TARGET):
        target = seen.get(name)
        if target is None:
            found.append(f"{name} (no such backup target)")
            continue
        if target.url is None:
            found.append(f"{name} (disarmed: backupTargetURL is empty)")
            continue
        read_s = longhorn_backups.rfc3339_to_epoch(target.synced)
        if not target.available:
            found.append(f"{name} (armed, available=False)")
        elif read_s is None:
            found.append(f"{name} (never read — {force})")
        elif now - read_s >= SYNC_MAX_AGE_S:
            found.append(
                f"{name} (last read {int((now - read_s) / 60)} minutes ago, the limit "
                f"is under 60 — {force})"
            )
        elif name not in held:
            found.append(f"{name} (no BackupVolume yet — {force})")
    return found


def provisioned_empty(
    backup_volumes: Sequence[BackupVolume], volumes: Sequence[LonghornVolume]
) -> list[str]:
    """Live volumes bound to a backed-up PVC's name that were not created from a backup.

    A volume named as its `BackupVolume`'s `spec.volumeName` is the original volume, which only
    an etcd restore (or a cluster that never lost it) brings back. It is reported with that
    cause, since "Flux ran first" would send the operator after the wrong fault.
    """
    backed_up: dict[tuple[str, str], BackupVolume] = {}
    for backup_volume in backup_volumes:
        if backup_volume.pvc is not None:
            backed_up.setdefault(backup_volume.pvc, backup_volume)
    found = []
    for volume in volumes:
        pvc = volume.pvc
        if pvc not in backed_up or volume.from_backup:
            continue
        backup_volume, original = backed_up[pvc].name, backed_up[pvc].volume
        if original and volume.name == original:
            found.append(
                f"{pvc[0]}/{pvc[1]} is bound to its original volume {original}, "
                f"never lost or brought back as an object by an etcd restore — a healthy one "
                f"needs no restore; restore a faulted one from {backup_volume} only when "
                f"daniel-server is up and holds no usable copy, by *Restoring a volume under its "
                f"own name*, because the delete also removes the claim ({RUNBOOK})"
            )
            continue
        found.append(
            f"{pvc[0]}/{pvc[1]} is bound to {volume.name}, provisioned empty — "
            f"Flux ran before the restore (backup volume {backup_volume})"
        )
    return found


def _backup_volumes(tools: Tools) -> list[BackupVolume]:
    return cluster_items(tools, BACKUP_VOLUMES_ARGS, BackupVolume.from_item)


def _gate_read(tools: Tools, now: float) -> list[str]:
    targets = cluster_items(tools, TARGETS_ARGS, BackupTarget.from_item)
    return unread_targets(targets, _backup_volumes(tools), now)


def _gate_not_provisioned(tools: Tools, _now: float) -> list[str]:
    volumes = cluster_items(tools, VOLUMES_ARGS, LonghornVolume.from_item)
    return provisioned_empty(_backup_volumes(tools), volumes)


# Order is the runbook's, and the exit code is the position. Append; never reorder.
GATES = (
    Gate(1, "each store was read since the rebuild", _gate_read),
    Gate(2, "no backed-up volume provisioned empty", _gate_not_provisioned),
)


def run_gates(
    tools: Tools = DEFAULT_TOOLS, now: float | None = None, out: TextIO = sys.stdout
) -> int:
    """Run every gate in order, print one line per gate, and return the exit code."""
    now = time.time() if now is None else now
    return gate_runner.run_gates(GATES, RUNBOOK, tools, now, out=out)


def main(argv: list[str] | None = None) -> int:
    return gate_runner.cli(__doc__ or "", argv, run_gates)
