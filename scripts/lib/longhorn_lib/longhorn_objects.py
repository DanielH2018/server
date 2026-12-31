"""Typed views of a Longhorn Volume, Snapshot and BackupTarget, built on `lib.k8s_objects`.

Each record owns its field names, the defaults for a missing field and the one rule each
derived value follows. Every `from_item` takes one parsed object and never raises on a missing
field: a missing string is "", and a state the enum does not know reads as its `UNKNOWN` member.

Typical usage example:

    volumes = [LonghornVolume.from_item(item) for item in items]
    attached = {v.name for v in volumes if v.state is VolumeState.ATTACHED}
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from lib.k8s_objects import K8sObject

from .longhorn_backups import GROUP_LABEL_PREFIX, TIER_SINCE_ANNOTATION


class VolumeState(StrEnum):
    """A Longhorn Volume's `.status.state`."""

    CREATING = "creating"
    ATTACHING = "attaching"
    ATTACHED = "attached"
    DETACHING = "detaching"
    DETACHED = "detached"
    DELETING = "deleting"
    UNKNOWN = "unknown"

    @classmethod
    def _missing_(cls, value: object) -> VolumeState:
        return cls.UNKNOWN


@dataclass(frozen=True)
class LonghornVolume:
    """One `volumes.longhorn.io` object.

    Attributes:
        name: `.metadata.name`, which is also the PV's name.
        labels: `.metadata.labels`.
        groups: every RecurringJob group a `<GROUP_LABEL_PREFIX><group>` label names, in label
            order. kubectl emits keys sorted.
        state: `.status.state`.
        robustness: `.status.robustness`, raw, so a value no allow-list knows stays visible.
        pvc: `(namespace, pvcName)` from `.status.kubernetesStatus`; each is "" when unbound.
        from_backup: whether `.spec.fromBackup` names the backup the volume was restored from.
        created: `.metadata.creationTimestamp`, raw RFC 3339.
        backup_target: `.spec.backupTargetName`, the BackupTarget it backs up to; "" when unset.
        tier_since: the `TIER_SINCE_ANNOTATION` time it joined its backup tier; "" when never
            moved.
    """

    name: str
    labels: Mapping[str, str]
    groups: tuple[str, ...]
    state: VolumeState
    robustness: str
    pvc: tuple[str, str]
    from_backup: bool
    created: str
    backup_target: str
    tier_since: str

    @property
    def group(self) -> str | None:
        """The last of `groups`, which is the greatest name; None when there is none."""
        return self.groups[-1] if self.groups else None

    @classmethod
    def from_item(cls, item: Mapping) -> LonghornVolume:
        """One entry of `kubectl get volumes.longhorn.io -o json`'s `.items`, or a single read."""
        obj = K8sObject.from_item(item)
        bound = obj.status.get("kubernetesStatus") or {}
        return cls(
            name=obj.name,
            labels=obj.labels,
            groups=tuple(
                key.removeprefix(GROUP_LABEL_PREFIX)
                for key in obj.labels
                if key.startswith(GROUP_LABEL_PREFIX)
            ),
            state=VolumeState(obj.status.get("state")),
            robustness=str(obj.status.get("robustness") or ""),
            pvc=(str(bound.get("namespace") or ""), str(bound.get("pvcName") or "")),
            from_backup=bool(obj.spec.get("fromBackup")),
            created=str((item.get("metadata") or {}).get("creationTimestamp") or ""),
            backup_target=str(obj.spec.get("backupTargetName") or ""),
            tier_since=str(obj.annotations.get(TIER_SINCE_ANNOTATION) or ""),
        )


@dataclass(frozen=True)
class LonghornSnapshot:
    """One `snapshots.longhorn.io` object.

    Attributes:
        name: `.metadata.name`.
        volume: `.spec.volume`, the Longhorn volume it was taken of.
        created: `.status.creationTime`, raw RFC 3339.
        job: `.status.labels.RecurringJob`, the job that took it; "" for a hand-taken one.
        removed: whether `.status.markRemoved` is set. An unpopulated one is absent, not false.
        ready: whether `.status.readyToUse` is exactly true.
    """

    name: str
    volume: str
    created: str
    job: str
    removed: bool
    ready: bool

    @classmethod
    def from_item(cls, item: Mapping) -> LonghornSnapshot:
        """One entry of `kubectl get snapshots.longhorn.io -o json`'s `.items`."""
        obj = K8sObject.from_item(item)
        labels = obj.status.get("labels") or {}
        return cls(
            name=obj.name,
            volume=str(obj.spec.get("volume") or ""),
            created=str(obj.status.get("creationTime") or ""),
            job=str(labels.get("RecurringJob") or ""),
            removed=bool(obj.status.get("markRemoved")),
            ready=obj.status.get("readyToUse") is True,
        )


@dataclass(frozen=True)
class BackupTarget:
    """One `backuptargets.longhorn.io` object.

    Attributes:
        name: `.metadata.name`.
        url: `.spec.backupTargetURL`, or None when it is absent or blank. A blank URL is the
            deliberate disarm (`k3s_longhorn_backup_armed: false`). A reader that could not
            read the target has no `BackupTarget` and must not report it disarmed.
        available: whether `.status.available` is exactly true. Longhorn reads the store
            only when it syncs, so this is as old as `synced`.
        message: the message of the first condition the target lists, or "".
        synced: `.status.lastSyncedAt`, raw RFC 3339; "" when the store was never read.
    """

    name: str
    url: str | None
    available: bool
    message: str
    synced: str

    @classmethod
    def from_item(cls, item: Mapping) -> BackupTarget:
        """One BackupTarget object, from a list's `.items` or a single read."""
        obj = K8sObject.from_item(item)
        url = str(obj.spec.get("backupTargetURL") or "").strip()
        first = next(iter(obj.conditions.values()), None)
        return cls(
            name=obj.name,
            url=url or None,
            available=obj.status.get("available") is True,
            message=first.message if first else "",
            synced=str(obj.status.get("lastSyncedAt") or ""),
        )
