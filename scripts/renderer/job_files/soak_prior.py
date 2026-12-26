"""Which faults predate R, so the soak does not blame R for them.

`prior_loop` answers for a container that restarted in a pod R created, and `flux_soak.judge_pods`
asks it of each restart it would fail. Only a Deployment's container can be answered for: the soak
reads the old pod template from its ReplicaSet, and its RBAC reads no ControllerRevision.
`failing_before` answers for a Kustomization that does not read Ready at R. `flux_soak.py` imports
both, and the soak ConfigMap carries this module beside that script.
"""

from collections.abc import Collection, Mapping
from typing import NamedTuple

from k8s_conditions import ConditionStatus  # pyright: ignore[reportMissingImports]  # the Job stages it beside this file
from soak_pods import WorkloadPod, controller_of
from soak_reads import Reads, parse_time
from soak_stores import FLUX_NAMESPACE, stores

# Containers seen in back-off, each with its pod's controller. kubelet resets a back-off once the
# container runs for 10 minutes, so 11 minutes reach the last back-off of a loop and no older one.
LOOPS = (
    'last_over_time({__name__=~"kube_pod_(init_)?container_status_waiting_reason",'
    'reason="CrashLoopBackOff"}[11m]) * on(namespace, pod) group_left(owner_name) '
    "max by (namespace, pod, owner_name) "
    '(last_over_time(kube_pod_owner{owner_is_controller="true"}[11m]))'
)

# How far back a Kustomization's last settled report may lie. It reads Unknown while its health
# checks run, so this must exceed the longest `timeout` of any but the soak's.
SETTLED_REACH_SECONDS = 10800
# How long a Kustomization must have gone without reading Ready to count as failing. One that waits
# on a dependency reads False too, and the series carry no reason. The longest such wait in three
# days of deploys was 10 minutes.
FAILING_SECONDS = 1800
# How long before T0 `homelab` may have left the base, when no revision since has passed.
BASE_REACH_SECONDS = 86400


class Prior(NamedTuple):
    """Whether R is not to blame for a restart, and why.

    `why` is empty when no old pod of the container's workload showed it looping.
    """

    excused: bool
    why: str = ""


def _runs_from(template: Mapping, container: str) -> dict[str, object]:
    metadata, spec = template["metadata"], template["spec"]
    return {
        **spec,
        "containers": [c for c in spec["containers"] if c["name"] == container],
        "annotations": metadata.get("annotations") or {},
        "labels": {
            k: v
            for k, v in (metadata.get("labels") or {}).items()
            if k != "pod-template-hash"
        },
    }


def changed_inputs(old: Mapping, new: Mapping, container: str) -> list[str]:
    """The pod template fields that differ between `old` and `new`, less the other `containers`.

    The annotations count, because the renderer stamps a checksum of the ConfigMaps and Secrets a
    workload reads there. So does every initContainer, which may write what `container` reads.
    """
    before, after = _runs_from(old, container), _runs_from(new, container)
    return sorted(
        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
    )


def has_passed(reads: Reads, created: float, t0: float, base: str, gap: int) -> bool:
    """Whether a revision has passed its soak between `created`, a ReplicaSet's creation, and `t0`.

    `last-good` names a revision only once it passes, and it holds `base` at `t0`. So a report of
    any other revision after `created` precedes a pass. A report trails the move by up to `gap`,
    so the ones within `gap` of `created` prove nothing. The ReplicaSet may be older than
    Prometheus's oldest report.
    """
    reach = int(t0 - created) - gap
    if reach <= 0:
        return False
    reports = reads.query(
        f"group by (revision) (last_over_time({stores('last-good')}[{reach}s]))", t0
    )
    return any(s["metric"].get("revision", base) != base for s in reports)


def _looping(reads: Reads, owned: WorkloadPod, container: str, at: float) -> list[str]:
    """The controllers of `owned`'s workload whose pods had `container` in back-off before `at`."""
    namespace = owned.pod["metadata"]["namespace"]
    owners = {
        s["metric"]["owner_name"]
        for s in reads.query(LOOPS, at)
        if (s["metric"]["namespace"], s["metric"]["container"])
        == (namespace, container)
    }
    # A Deployment names its ReplicaSets `<deployment>-<hash>`.
    return sorted(
        name
        for name in owners
        if (name.rpartition("-")[0] if owned.kind == "Deployment" else name)
        == owned.workload
    )


def _replicaset(reads: Reads, namespace: str, name: str) -> Mapping | None:
    """The ReplicaSet `name`, or None when it is gone, for which a plain GET would raise."""
    path = f"/apis/apps/v1/namespaces/{namespace}/replicasets"
    items = reads.api(f"{path}?fieldSelector=metadata.name%3D{name}")["items"]
    return items[0] if items else None


def prior_loop(
    reads: Reads, owned: WorkloadPod, container: str, t0: float, base: str, gap: int
) -> Prior:
    """Whether `container` of `owned` was crash-looping before `t0` and R left it as it was.

    Args:
        base: the artifact revision `last-good` held when the soak started, or "" when unusable.
        gap: the longest a kube-state-metrics report trails what it reports, in seconds.

    Raises:
        SoakError: a read failed, a TransientError when a retry may succeed.
    """
    looping = _looping(reads, owned, container, t0)
    if owned.kind != "Deployment":
        why = f"the soak cannot read a {owned.kind}'s old pod template"
        return Prior(False, why if looping else "")
    namespace = owned.pod["metadata"]["namespace"]
    new = _replicaset(reads, namespace, controller_of(owned.pod)["name"])
    if not looping:
        # R may change what this workload depends on before it changes the workload itself.
        rolled = parse_time(new["metadata"]["creationTimestamp"]) if new else t0
        if rolled > t0 and _looping(reads, owned, container, rolled):
            return Prior(False, "that began after R reached the cluster")
        return Prior(False)
    whys = []
    for name in looping:
        old = _replicaset(reads, namespace, name)
        if old is None or new is None:
            whys.append("a ReplicaSet that holds its pod template is gone")
            continue
        changed = changed_inputs(
            old["spec"]["template"], new["spec"]["template"], container
        )
        created = parse_time(old["metadata"]["creationTimestamp"])
        if changed:
            whys.append(f"R changed its pod's {', '.join(changed)}")
        elif not base:
            whys.append("no last-good revision could be read")
        elif not has_passed(reads, created, t0, base, gap):
            whys.append("no revision that ran it is known to have passed")
        else:
            return Prior(True, f"{name} was crash-looping before R")
    return Prior(False, whys[0])


def _settled_failing(reads: Reads, names: Collection[str], at: float) -> frozenset[str]:
    """Those of `names` that by `at` had read Ready False for `FAILING_SECONDS`, Unknown aside."""
    series = reads.query(
        'gotk_resource_info{customresource_kind="Kustomization",'
        f'exported_namespace="{FLUX_NAMESPACE}",name=~"{"|".join(sorted(names))}",'
        f'ready!="{ConditionStatus.UNKNOWN}"}}[{SETTLED_REACH_SECONDS}s]',
        at,
    )
    reports: dict[str, list[tuple[float, bool]]] = {}
    for s in series:
        failed = s["metric"].get("ready") == ConditionStatus.FALSE
        reports.setdefault(s["metric"]["name"], []).extend(
            (float(stamp), failed) for stamp, _ in s["values"]
        )
    failing = set()
    for name, seen in reports.items():
        ready = max((stamp for stamp, failed in seen if not failed), default=0.0)
        since = min(
            (stamp for stamp, failed in seen if failed and stamp > ready), default=at
        )
        if at - since >= FAILING_SECONDS:
            failing.add(name)
    return frozenset(failing)


def failing_before(
    reads: Reads, names: Collection[str], t0: float, base: str
) -> frozenset[str]:
    """The Kustomizations of `names` that were failing at `t0` and when `homelab` last held `base`.

    The second instant leaves out a failure that a revision which never passed introduced. A name
    still queued behind the revision before R is left out too, by `FAILING_SECONDS`.

    Args:
        base: the artifact revision `last-good` held when the soak started.

    Raises:
        SoakError: a read failed, a TransientError when a retry may succeed.
    """
    # `prod` and `last-good` name one artifact by the same digest, each behind its own tag.
    digest = base.partition("@")[2]
    held = [
        float(at)
        for s in reads.query(f"{stores('homelab')}[{BASE_REACH_SECONDS}s]", t0)
        if s["metric"].get("revision", "").partition("@")[2] == digest
        for at, _ in s["values"]
    ]
    if not held:
        return frozenset()
    return _settled_failing(reads, names, t0) & _settled_failing(
        reads, names, max(held)
    )
