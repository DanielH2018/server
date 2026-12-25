"""Whether a container that restarted in a pod R created was crash-looping before R, unchanged by R.

`flux_soak.judge_pods` asks this of each restart it would fail. Only a Deployment's container can
be answered for: the soak reads the old pod template from its ReplicaSet, and its RBAC reads no
ControllerRevision. `flux_soak.py` imports it, and the soak ConfigMap carries it beside that script.
"""

from collections.abc import Mapping
from typing import NamedTuple

from soak_pods import WorkloadPod, controller_of
from soak_reads import Reads, parse_time
from soak_stores import stores

# Containers seen in back-off, each with its pod's controller. kubelet resets a back-off once the
# container runs for 10 minutes, so 11 minutes reach the last back-off of a loop and no older one.
LOOPS = (
    'last_over_time({__name__=~"kube_pod_(init_)?container_status_waiting_reason",'
    'reason="CrashLoopBackOff"}[11m]) * on(namespace, pod) group_left(owner_name) '
    "max by (namespace, pod, owner_name) "
    '(last_over_time(kube_pod_owner{owner_is_controller="true"}[11m]))'
)


class Prior(NamedTuple):
    """Whether R is not to blame for a restart, and why.

    `why` is empty when no pod of the container's workload showed it looping before R.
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


def _has_passed(reads: Reads, created: float, base: str, gap: int) -> bool:
    """Whether a revision has passed its soak since `created`, a ReplicaSet's creation.

    `last-good` names a revision only once it passes. So a ReplicaSet created while `last-good`
    already held `base` came from a later revision, which has not passed. A report trails the move
    by up to `gap`, so the read reaches `gap` past `created`.
    """
    held_near = f"last_over_time({stores('last-good')}[{2 * gap}s])"
    reports = reads.query(held_near, created + gap)
    held = {s["metric"]["revision"] for s in reports if "revision" in s["metric"]}
    return bool(held) and base not in held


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
    namespace = owned.pod["metadata"]["namespace"]
    deployment = owned.kind == "Deployment"
    owners = {
        s["metric"]["owner_name"]
        for s in reads.query(LOOPS, t0)
        if (s["metric"]["namespace"], s["metric"]["container"])
        == (namespace, container)
    }
    # A Deployment names its ReplicaSets `<deployment>-<hash>`.
    looping = sorted(
        name
        for name in owners
        if (name.rpartition("-")[0] if deployment else name) == owned.workload
    )
    if not looping:
        return Prior(False)
    if not deployment:
        return Prior(False, f"the soak cannot read a {owned.kind}'s old pod template")
    new = _replicaset(reads, namespace, controller_of(owned.pod)["name"])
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
        elif not _has_passed(reads, created, base, gap):
            whys.append("no revision that ran it is known to have passed")
        else:
            return Prior(True, f"{name} was crash-looping before R")
    return Prior(False, whys[0])
