"""Run the stop conditions of `docs/recovery/upgrades/longhorn-upgrade.md` in order, exit code naming the first failure.

Longhorn supports no downgrade, so the backup is the whole safety net and the runbook's gate section
is what proves the net is there. Each is a verdict over what the cluster or the drill answered, the
runner stops at the first failure, and the exit code is the gate number (the shape
`k3s_upgrade.py` sets).

The gates, in the order the runbook gives them:

  1. The backup target is armed and reachable. `default` must carry a URL, and every target
     that carries one must report `available`. An armed target that is not available means the
     backups it holds cannot be listed, let alone restored.
  2. A restore has actually succeeded, recently. A green backup job is not proof — on
     2026-08-15 a B2 cap denial read as "cannot find volume.cfg in backupstore". The nightly
     restore drill writes its `last-success` stamp only after its data assertions pass; the
     stamp must be younger than `k3s_longhorn_restore_drill_max_age_days` (the k3s role's
     defaults — backup health's check 7 uses the same number). The gate reads the stamp from
     the drill's ConfigMap, `longhorn-restore-drill-stamps` in
     `k3s_longhorn_restore_drill_namespace`. An absent ConfigMap, or one with no
     `last-success`, fails the gate.
  3. Every volume is accounted for: attached or detached, and healthy (an idle volume reports
     `unknown`). A volume mid-attach, `degraded` or `faulted` before the hop cannot be told
     apart from upgrade damage after it.
  4. The engines run on one image. `concurrent-automatic-engine-upgrade-per-node-limit` is 3
     here (upstream ships 0), so engines follow the manager on their own; a previous hop's image
     still holding references means engine lag that compounds across hops. Every engine image
     must be `deployed`.

Every cluster read goes through `lib.kubectl` with the cluster named `prod`, so the gates run
from any host with the read-only kubeconfig. A failed ConfigMap read is exit 69.

Exit codes:
  0      every gate passed
  1..4   the first gate that failed, by its number above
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
    cluster_items,
    unreachable_targets,
    unsafe_volumes,
)
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_objects import BackupTarget, K8sObject, LonghornVolume, VolumeState
from lib.kubectl import DEFAULT_TOOLS, Tools, kubectl
from lib.repo_paths import K3S_HOST_CHECKS_DEFAULTS

# The backup target names, shared with the backup-health cron; it imports host_lib.
from lib import host_modules

from lib.longhorn_lib import longhorn_backups
from lib.longhorn_lib import longhorn_restore_drill_stamps as drill_stamps

RUNBOOK = "docs/recovery/upgrades/longhorn-upgrade.md"

MAX_AGE_KEY = "k3s_longhorn_restore_drill_max_age_days"
NAMESPACE_KEY = "k3s_longhorn_restore_drill_namespace"

# The target the runbook's own block names. Others (`r2`) are checked when armed.
REQUIRED_TARGETS = (longhorn_backups.B2_TARGET,)

SETTLED_STATES = frozenset({VolumeState.ATTACHED, VolumeState.DETACHED})

ENGINE_IMAGES_ARGS = (
    "-n",
    LONGHORN_NS,
    "get",
    "engineimages.longhorn.io",
    "-o",
    "json",
)


# ── the gates, as pure verdicts over what the cluster or the tree answered ──────────────────


def restore_drill_max_age_s(defaults_file: _Path = K3S_HOST_CHECKS_DEFAULTS) -> float:
    """The drill's freshness window in seconds, read from the k3s role's defaults."""
    defaults = as_object(
        yaml_fast.safe_load(defaults_file.read_text()), defaults_file.name
    )
    return float(str(defaults[MAX_AGE_KEY])) * 86400


def restore_drill_namespace(defaults_file: _Path = K3S_HOST_CHECKS_DEFAULTS) -> str:
    """The namespace of the drill's stamp ConfigMap, read from the k3s role's defaults."""
    defaults = as_object(
        yaml_fast.safe_load(defaults_file.read_text()), defaults_file.name
    )
    return str(defaults[NAMESPACE_KEY])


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


def stale_restore_drill(
    stamps: drill_stamps.DrillStamps, max_age_s: float, now: float
) -> list[str]:
    """Why the drill stamp does not prove a recent restore, or nothing when it does.

    `last-success` is one unix epoch. Absent or unparseable is a failure, not a skip: a drill
    that has never passed is the state most worth reporting.
    """
    if stamps.last_success is None:
        return [f"<{stamps.where} does not exist — no restore drill has ever passed>"]
    try:
        epoch = float(stamps.last_success.strip())
    except ValueError as exc:
        return [f"<cannot read an epoch from {stamps.where}: {exc}>"]
    age_s = now - epoch
    if age_s > max_age_s:
        return [
            f"last restore drill passed {age_s / 86400:.1f} days ago "
            f"(window {max_age_s / 86400:.0f} days)"
        ]
    return []


def unaccounted_volumes(volumes: Sequence[LonghornVolume]) -> list[str]:
    """`name (state)` for a volume mid-flight, plus `unsafe_volumes` for the robustness.

    A state `VolumeState` does not know reads as `unknown`, which is not settled.
    """
    found = [
        f"{volume.name} (state={volume.state})"
        for volume in volumes
        if volume.state not in SETTLED_STATES
    ]
    return found + unsafe_volumes(volumes)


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


def lagging_engine_images(images: Sequence[EngineImage]) -> list[str]:
    """Engine images not `deployed`, and every referenced image when more than one is."""
    found = []
    referenced = []
    for engine in images:
        if engine.state != "deployed":
            found.append(f"{engine.image} (state={engine.state or 'none reported'})")
        if engine.refs > 0:
            referenced.append(f"{engine.image} ({engine.refs} references)")
    if len(referenced) > 1:
        found.extend(referenced)
    return found


# ── the runner ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Env:
    """What the gates read besides the cluster; a test hands the runner one built on fakes.

    Attributes:
        tools: the kubectl boundary.
        max_age_s: the drill's freshness window in seconds.
        now: the clock, as a unix epoch.
        namespace: the namespace of the drill's stamp ConfigMap.
    """

    tools: Tools
    max_age_s: float
    now: float
    namespace: str


def _gate_target(env: Env) -> list[str]:
    targets = cluster_items(env.tools, TARGETS_ARGS, BackupTarget.from_item)
    return unreachable_targets(targets, REQUIRED_TARGETS)


def _gate_drill(env: Env) -> list[str]:
    stamps = read_drill_stamps(env.tools, env.namespace)
    return stale_restore_drill(stamps, env.max_age_s, env.now)


def _gate_volumes(env: Env) -> list[str]:
    volumes = cluster_items(env.tools, VOLUMES_ARGS, LonghornVolume.from_item)
    return unaccounted_volumes(volumes)


def _gate_engines(env: Env) -> list[str]:
    images = cluster_items(env.tools, ENGINE_IMAGES_ARGS, EngineImage.from_item)
    return lagging_engine_images(images)


# Order is the runbook's, and the exit code is the position. Append; never reorder.
GATES = (
    Gate(1, "the backup target is armed and available", _gate_target),
    Gate(2, "a restore drill passed recently", _gate_drill),
    Gate(3, "every volume settled and healthy", _gate_volumes),
    Gate(4, "every engine on one deployed image", _gate_engines),
)


def run_gates(
    tools: Tools = DEFAULT_TOOLS,
    max_age_s: float | None = None,
    now: float | None = None,
    out: TextIO = sys.stdout,
) -> int:
    """Run every gate in order, print one line per gate, and return the exit code."""
    env = Env(
        tools=tools,
        max_age_s=restore_drill_max_age_s() if max_age_s is None else max_age_s,
        now=time.time() if now is None else now,
        namespace=restore_drill_namespace(),
    )
    return gate_runner.run_gates(GATES, RUNBOOK, env, out=out)


def main(argv: list[str] | None = None) -> int:
    return gate_runner.cli(__doc__ or "", argv, run_gates)
