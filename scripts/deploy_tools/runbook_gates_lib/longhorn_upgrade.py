"""Run the stop conditions of `docs/recovery/upgrades/longhorn-upgrade.md` in order, exit code naming the first failure.

Longhorn supports no downgrade, so the backup is the whole safety net and the runbook's gate section
is what proves the net is there. Each is a verdict over what the cluster or the drill answered, the
runner stops at the first failure, and the exit code is the gate number (the shape
`k3s_upgrade.py` sets).

The gates, in the order the runbook gives them:

  1. Every backed-up volume has a good copy, judged by backup health's own functions
     (`lib/longhorn_lib/longhorn_backup_health_logic.py`) and limits (the k3s host checks'
     defaults). A volume in a backup tier needs a completed backup within its tier's age limit,
     with no failed backup since and none still running. The gate also refuses a backup target
     that is missing, held by the break-glass annotation or marked unavailable, a volume on a
     disarmed target, and a restore drill that has not passed within its window. A green backup
     job is not proof of a restore: on 2026-08-15 a B2 cap denial read as "cannot find
     volume.cfg in backupstore". The nightly drill writes its `last-success` stamp only after its
     data assertions pass, to the ConfigMap `longhorn-restore-drill-stamps` in `k8s_namespace`.
     No volume in any tier fails the gate.
  2. Every volume is accounted for: attached or detached, and healthy (an idle volume reports
     `unknown`). A volume mid-attach, `degraded` or `faulted` before the hop cannot be told
     apart from upgrade damage after it. A list of no volumes at all fails the gate too.
  3. The engines run on Longhorn's own default image. `concurrent-automatic-engine-upgrade-per-node-limit`
     is 3 here (upstream ships 0), so engines follow the manager on their own; a previous hop's
     image still holding references means engine lag that compounds across hops. Every engine
     image must be `deployed`, and the one image in use must be the setting
     `default-engine-image`. A list of no engine images at all fails the gate too.

Every cluster read goes through `lib.kubectl` with the cluster named `prod`, so the gates run
from any host with the read-only kubeconfig. A failed ConfigMap read is exit 69.

Exit codes:
  0      every gate passed
  1..3   the first gate that failed, by its number above
  69     the cluster could not be asked (no kubectl, no readable kubeconfig, wrong cluster,
         or a list that returned nothing parseable)

Usage:
    uv run python scripts/deploy_tools/runbook_gates.py longhorn-upgrade
"""

import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path as _Path
from typing import TextIO


from deploy_tools.runbook_gates_lib import gate_runner
from deploy_tools.runbook_gates_lib.gate_runner import (
    LONGHORN_NS,
    TARGETS_ARGS,
    VOLUMES_ARGS,
    CLUSTER,
    Gate,
    Unreadable,
    cluster_check,
    cluster_doc,
    cluster_items,
)
from lib import yaml_fast
from lib.estate import group_var
from lib.json_types import as_object
from lib.k8s_objects import K8sObject
from lib.longhorn_lib.longhorn_objects import LonghornVolume, VolumeState
from lib.kubectl import DEFAULT_TOOLS, Tools, kubectl
from lib.repo_paths import K3S_HOST_CHECKS_DEFAULTS

# The backup target names, shared with the backup-health cron; it imports host_lib.
from lib import host_modules
import k3s_gates

from lib.longhorn_lib import longhorn_backup_health_logic as health
from lib.longhorn_lib import longhorn_backups
from lib.longhorn_lib import longhorn_cluster_state as cluster_state
from lib.longhorn_lib import longhorn_restore_drill_stamps as drill_stamps

RUNBOOK = "docs/recovery/upgrades/longhorn-upgrade.md"

SETTLED_STATES = frozenset({VolumeState.ATTACHED, VolumeState.DETACHED})

BACKUPS_ARGS = ("-n", LONGHORN_NS, *longhorn_backups.LIST_ARGS)

DEFAULT_ENGINE_ARGS = (
    "-n",
    LONGHORN_NS,
    "get",
    "settings.longhorn.io",
    "default-engine-image",
    "-o",
    "json",
)

# A Backup in one of these states is still being written. "" is one Longhorn has not picked up.
RUNNING_STATES = frozenset({"", "Pending", "InProgress"})

ENGINE_IMAGES_ARGS = (
    "-n",
    LONGHORN_NS,
    "get",
    "engineimages.longhorn.io",
    "-o",
    "json",
)


@dataclass(frozen=True)
class Limits:
    """Backup health's own limits, from the k3s host checks' defaults.

    Attributes:
        max_age_s: the oldest a daily volume's newest copy may be.
        weekly_max_age_s: the same for a weekly volume.
        drill_max_age_days: the restore drill's freshness window.
    """

    max_age_s: float
    weekly_max_age_s: float
    drill_max_age_days: int


def backup_limits(defaults_file: _Path = K3S_HOST_CHECKS_DEFAULTS) -> Limits:
    """The limits backup health runs with."""
    defaults = as_object(
        yaml_fast.safe_load(defaults_file.read_text()), defaults_file.name
    )

    def number(key: str) -> int:
        return int(str(defaults[key]))

    return Limits(
        max_age_s=number("k3s_longhorn_backup_max_age_hours") * 3600,
        weekly_max_age_s=number("k3s_longhorn_weekly_backup_max_age_hours") * 3600,
        drill_max_age_days=number("k3s_longhorn_restore_drill_max_age_days"),
    )


def read_drill_stamps(tools: Tools, namespace: str) -> drill_stamps.DrillStamps:
    """The drill's stamps from its ConfigMap in `namespace`; an absent ConfigMap has no success.

    Raises:
        Unreadable: kubectl failed, or printed something that is not a ConfigMap.
    """
    args = ("-n", namespace, *drill_stamps.CONFIGMAP_GET_ARGS)
    proc = kubectl(CLUSTER, *args, tools=tools)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:160] or "(no output)"
        raise Unreadable(f"`kubectl {' '.join(args)}` failed: {detail}")
    try:
        configmap = drill_stamps.parse_configmap(proc.stdout)
    except ValueError as exc:
        raise Unreadable(f"`kubectl {' '.join(args)}` returned {exc}") from None
    return drill_stamps.from_configmap(configmap, namespace)


def volumes_without_a_good_copy(
    volumes: Sequence[LonghornVolume],
    backup_items: list[dict],
    disarmed_targets: Sequence[str],
    limits: Limits,
    now: float,
) -> list[str]:
    """Why each volume in a backup tier has no copy an upgrade could fall back on."""
    newest = health.newest_completed(backup_items)
    claims: dict[str, str] = {}
    found = []
    for tier in health.backup_tiers(limits.max_age_s, limits.weekly_max_age_s):
        for volume in volumes:
            if not tier.holds(volume):
                continue
            claim = claims[volume.name] = "/".join(volume.pvc)
            target = volume.backup_target or longhorn_backups.B2_TARGET
            taken_s = newest.get(volume.name)
            if target in disarmed_targets:
                found.append(f"{claim}: its backup target {target} is disarmed")
            elif taken_s is None:
                found.append(f"{claim}: no completed backup")
            elif now - taken_s > tier.max_age_s:
                found.append(
                    f"{claim}: the newest completed backup is "
                    f"{int((now - taken_s) / 3600)}h old "
                    f"({tier.name} limit {int(tier.max_age_s / 3600)}h)"
                )
    if not claims:
        return ["no volume is in a backup tier, so there is no copy to judge"]
    # Every age: a failure no later backup replaced still counts.
    for name, vol in health.failed_backups(backup_items, float("-inf")):
        if vol in claims:
            found.append(
                f"{claims[vol]}: backup {name} failed, and none completed since"
            )
    for item in backup_items:
        meta = item.get("metadata") or {}
        status = item.get("status") or {}
        vol = (meta.get("labels") or {}).get("backup-volume") or status.get(
            "volumeName"
        )
        if vol in claims and str(status.get("state") or "") in RUNNING_STATES:
            found.append(f"{claims[vol]}: backup {meta.get('name')} is still running")
    return found


def unaccounted_volumes(get: k3s_gates.Getter) -> list[str]:
    """`k3s_gates.check_volumes`'s refusals, plus one for each volume mid-flight.

    A state `VolumeState` does not know reads as `unknown`, which is not settled.
    """
    doc = get(k3s_gates.VOLUMES_PATH)
    unsafe = k3s_gates.check_volumes(lambda _path: doc)
    volumes = [LonghornVolume.from_item(item) for item in doc["items"]]
    return unsafe + [
        f"volume {volume.name} is mid-flight (state={volume.state})"
        for volume in volumes
        if volume.state not in SETTLED_STATES
    ]


@dataclass(frozen=True)
class EngineImage:
    """One `engineimages.longhorn.io` object.

    Attributes:
        image: `.spec.image`, or `.metadata.name` when the spec names none.
        state: `.status.state`, raw; "" when unreported.
        refs: `.status.refCount`, the engines still running this image.
    """

    image: str
    state: str
    refs: int

    @classmethod
    def from_item(cls, item: Mapping) -> EngineImage:
        """One entry of `kubectl get engineimages.longhorn.io -o json`'s `.items`."""
        obj = K8sObject.from_item(item)
        return cls(
            image=str(obj.spec.get("image") or obj.name),
            state=str(obj.status.get("state") or ""),
            refs=int(obj.status.get("refCount") or 0),
        )


def lagging_engine_images(
    images: Sequence[EngineImage], default_image: str
) -> list[str]:
    """Engine images not `deployed`, and what is in use when that is not `default_image` alone."""
    found = []
    referenced = []
    for engine in images:
        if engine.state != "deployed":
            found.append(f"{engine.image} (state={engine.state or 'none reported'})")
        if engine.refs > 0:
            referenced.append(engine)
    if len(referenced) > 1:
        found.extend(f"{e.image} ({e.refs} references)" for e in referenced)
    elif referenced and referenced[0].image != default_image:
        found.append(
            f"{referenced[0].image} ({referenced[0].refs} references) is in use, and "
            f"Longhorn's default-engine-image is {default_image or 'unset'}"
        )
    return found


@dataclass(frozen=True)
class Env:
    """What the gates read besides the cluster; a test hands the runner one built on fakes.

    Attributes:
        tools: the kubectl boundary.
        limits: backup health's limits.
        now: the clock, as a unix epoch.
        namespace: the namespace of the drill's stamp ConfigMap.
    """

    tools: Tools
    limits: Limits
    now: float
    namespace: str


def _gate_copies(env: Env) -> list[str]:
    targets = cluster_state.targets_by_name(
        cluster_items(env.tools, TARGETS_ARGS, dict)
    )
    watched, disarmed, problems = cluster_state.watch_plan(targets)
    problems += health.check_target_availability(
        {name: targets[name] for name in watched if name in targets}
    )
    stamps = read_drill_stamps(env.tools, env.namespace)
    drill = health.check_restore_drill(
        stamps.last_success,
        stamps.where,
        env.now,
        env.limits.drill_max_age_days * 86400,
        env.limits.drill_max_age_days,
    )
    if drill:
        problems.append(drill)
    return [message for _rank, message in problems] + volumes_without_a_good_copy(
        cluster_items(env.tools, VOLUMES_ARGS, LonghornVolume.from_item),
        cluster_items(env.tools, BACKUPS_ARGS, dict),
        disarmed,
        env.limits,
        env.now,
    )


def _gate_volumes(env: Env) -> list[str]:
    return cluster_check(env.tools, unaccounted_volumes)


def _gate_engines(env: Env) -> list[str]:
    images = cluster_items(env.tools, ENGINE_IMAGES_ARGS, EngineImage.from_item)
    if not images:
        return ["no Longhorn engine image is listed"]
    setting = cluster_doc(env.tools, DEFAULT_ENGINE_ARGS)
    return lagging_engine_images(images, str(setting.get("value") or ""))


# Order is the runbook's, and the exit code is the position. Append; never reorder.
GATES = (
    Gate(1, "every backed-up volume has a good copy", _gate_copies),
    Gate(2, "every volume settled and healthy", _gate_volumes),
    Gate(3, "every engine on Longhorn's default image", _gate_engines),
)


def run_gates(
    tools: Tools = DEFAULT_TOOLS,
    now: float | None = None,
    out: TextIO = sys.stdout,
) -> int:
    """Run every gate in order, print one line per gate, and return the exit code."""
    env = Env(
        tools=tools,
        limits=backup_limits(),
        now=time.time() if now is None else now,
        namespace=group_var("k8s_namespace"),
    )
    return gate_runner.run_gates(GATES, RUNBOOK, env, out=out)


def main(argv: list[str] | None = None) -> int:
    return gate_runner.cli(__doc__ or "", argv, run_gates)
