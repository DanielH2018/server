"""The rollout half of `probe.py health` — a Deployment or DaemonSet's verdict.

`format_k8s_health` is pure: it takes a `Workload`, its `Pod`s and a `now`, and returns what to
print plus an exit code. `Workload.from_item` and `parse_pods` parse the kubectl documents.

WHAT "NOT FOUND" IS ALLOWED TO MEAN governs the message for an absent workload here. The
canonical statement of that rule is health.py's module docstring; `format_k8s_health`'s own
"no Deployment or DaemonSet in this namespace" is on the MAY-SKIP side of it, because the name
it was asked about was guessed from a deploy tag rather than resolved from rendered manifests.
Read that paragraph before rewording anything below.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from lib.exit_codes import PROBE_FAILED, PROBE_OK, PROBE_ROLLING
from lib.k8s_conditions import Condition
from lib.k8s_objects import K8sObject

# The probe takes one sample, so it reads how long ago the last restart was; wide
# because a sample can land anywhere in a crash cycle.
RECENT_RESTART_SECONDS = 180


def seconds_since(timestamp: str | None, now: datetime) -> float | None:
    """Seconds between an RFC3339 kubectl timestamp and `now`, or None if unparseable."""
    if not timestamp:
        return None
    try:
        when = datetime.fromisoformat(timestamp)
    except ValueError, TypeError:
        return None
    if when.tzinfo is None:
        return None
    return (now - when).total_seconds()


def _count(fields: Mapping, key: str, default: int = 0) -> int:
    value = fields.get(key, default)
    return value if isinstance(value, int) else default


@dataclass(frozen=True)
class Workload:
    """A Deployment, DaemonSet or StatefulSet, as the rollout verdict reads it.

    `desired`, `updated`, `ready` and `available` are the four rollout counts. DaemonSets carry
    them under different names, and `desired` is the count of nodes the scheduler picked rather
    than a spec field, so a DaemonSet pinned to one node is complete at 1/1, not at one-per-node.

    Attributes:
        daemonset: Whether `.kind` is DaemonSet.
        generation: `.metadata.generation`; 0 when absent.
        observed_generation: `.status.observedGeneration`; 0 when absent.
        desired: `spec.replicas` (1 when absent), or `desiredNumberScheduled`.
        updated: `updatedReplicas`, or `updatedNumberScheduled`.
        ready: `readyReplicas`, or `numberReady`.
        available: `availableReplicas`, or `numberAvailable`.
        replicas: `status.replicas`, which counts old and new pods together; 0 when absent.
        pod_labels: The pod template's labels.
    """

    daemonset: bool
    generation: int
    observed_generation: int
    desired: int
    updated: int
    ready: int
    available: int
    replicas: int
    pod_labels: Mapping[str, str]

    @classmethod
    def from_item(cls, item: Mapping) -> Workload:
        """One parsed workload document; a missing count reads 0."""
        obj = K8sObject.from_item(item)
        spec, status = obj.spec, obj.status
        meta = item.get("metadata") or {}
        template = ((spec.get("template") or {}).get("metadata") or {}).get("labels")
        daemonset = obj.kind == "DaemonSet"
        if daemonset:
            desired = _count(status, "desiredNumberScheduled")
            names = ("updatedNumberScheduled", "numberReady", "numberAvailable")
        else:
            desired = _count(spec, "replicas", 1)
            names = ("updatedReplicas", "readyReplicas", "availableReplicas")
        updated, ready, available = (_count(status, name) for name in names)
        return cls(
            daemonset=daemonset,
            generation=_count(meta, "generation"),
            observed_generation=_count(status, "observedGeneration"),
            desired=desired,
            updated=updated,
            ready=ready,
            available=available,
            replicas=_count(status, "replicas"),
            pod_labels=template or {},
        )

    @property
    def pod_selector(self) -> str:
        """The `-l` expression matching this workload's OWN pods, read from its pod labels.

        Not `app=<name>`. pihole-2's Deployment selects `app: pihole`, so `app=pihole-2` matched
        no pods at all while `app=pihole` matched both piholes' — and a pod query that matches
        nothing yields `restarts=0` with an empty recent-restart list, which is byte-identical
        to a genuinely quiet workload. That would leave the restart half of this gate silently
        inert.

        Nor `spec.selector.matchLabels`. `spec.selector` is `apps/v1` immutable, so a role
        running two instances off one pod template cannot discriminate them there: both pihole
        Deployments select `app: pihole`, and each therefore read the union of the two
        instances' pods. The pod template is where the discriminating label can live —
        pihole's carries `instance: pihole` / `instance: pihole-2` for exactly that reason
        (`k8s/roles/pihole/builder.py:deployment`), and the pihole web Service already
        selects on it. k8s requires `spec.template.metadata.labels` to be a superset of
        `spec.selector.matchLabels`, so this is never wider than the selector.

        It can be narrower than the running set during a deploy that changes a pod template
        label: pods from the previous revision do not carry the new label and drop out of the
        query. The rollout half of the gate still sees them, because that half reads the
        workload's own replica counts rather than this query.

        It is "" for a pod template with no labels, which the k8s API rejects, so it is
        unreachable. `k8s_pods_args` reads "" as its `app=<name>` guess: an empty `-l` would
        query every pod in the namespace.
        """
        return ",".join(f"{k}={v}" for k, v in sorted(self.pod_labels.items()))


@dataclass(frozen=True)
class ContainerRestart:
    """One long-running container's restart record.

    Attributes:
        where: `<pod>/<container>`, with `?` for a missing name.
        count: `restartCount`; 0 when absent.
        restarted_at: The latest the last restart can be:
            `lastState.terminated.finishedAt`, else `state.running.startedAt` (the
            runtime can lose the exit record, and the running process started after
            it), else None.
    """

    where: str
    count: int
    restarted_at: str | None


@dataclass(frozen=True)
class Pod:
    """One pod of a workload, as the restart check and the alert plane read it.

    Attributes:
        containers: The restart records of its regular containers and its native sidecars.
        ready: Its `Ready` condition, or None when it reports none.
    """

    containers: tuple[ContainerRestart, ...]
    ready: Condition | None

    @classmethod
    def from_item(cls, item: Mapping) -> Pod:
        """One entry of a pods list's `.items`.

        A native sidecar (an initContainer with `restartPolicy: Always`) reports under
        `initContainerStatuses`. A plain init container is left out: its restarts are retries
        before the pod started, such as a wait-for-<dependency> gate.
        """
        obj = K8sObject.from_item(item)
        pod_name = obj.name or "?"
        sidecars = {
            c.get("name")
            for c in obj.spec.get("initContainers") or []
            if c.get("restartPolicy") == "Always"
        }
        statuses = list(obj.status.get("containerStatuses") or []) + [
            cs
            for cs in obj.status.get("initContainerStatuses") or []
            if cs.get("name") in sidecars
        ]
        return cls(
            containers=tuple(
                ContainerRestart(
                    where=f"{pod_name}/{cs.get('name', '?')}",
                    count=_count(cs, "restartCount"),
                    restarted_at=(
                        ((cs.get("lastState") or {}).get("terminated") or {}).get(
                            "finishedAt"
                        )
                        or ((cs.get("state") or {}).get("running") or {}).get(
                            "startedAt"
                        )
                    ),
                )
                for cs in statuses
            ),
            ready=obj.conditions.get("Ready"),
        )


def parse_pods(doc: Mapping | None) -> list[Pod]:
    """The pods of a `kubectl get pods -o json` document; none for an absent document."""
    return [Pod.from_item(item) for item in (doc or {}).get("items") or []]


def format_k8s_health(
    deploy: Workload | None, pods: Sequence[Pod], service: str, now: datetime
) -> tuple[str, int]:
    """Summarize a workload's rollout + its pods' restarts. Returns (text, exit_code).

    Pure: takes the parsed workload, its pods and a `now`, returns what to print.
    `deploy` is a Deployment or a DaemonSet — several workloads here are DaemonSets (alloy,
    node-exporter, dri-device-plugin, ...) and a gate that silently could not check them
    would be a gate with holes exactly where the node-level agents are.

    exit_code is 0 only when the rollout is COMPLETE (the observed generation has caught up and
    every replica is updated, ready and available, and no old-ReplicaSet pod is still
    running) AND no container restarted within
    RECENT_RESTART_SECONDS. Both halves are load-bearing: readiness alone flips Available before
    a bad liveness probe starts killing the container, which produces a green deploy and a
    crashlooping workload.

    An incomplete rollout with no recent restart is PROBE_ROLLING: a later deploy of the same
    workload can start between two reads, so one read cannot tell it from a stuck rollout.
    """
    if deploy is None:
        return (
            f"{service}: no Deployment or DaemonSet in this namespace "
            "(wrong name, wrong namespace, or the deploy never ran?)",
            PROBE_FAILED,
        )

    desired, updated = deploy.desired, deploy.updated
    ready, available = deploy.ready, deploy.available
    # A spec edit bumps generation at once; observedGeneration lags until the controller acts, and
    # the old ReplicaSet satisfies every count meanwhile.
    stale = deploy.observed_generation < deploy.generation
    # Under maxSurge >= 1 an old pod can make ready, available and updated all equal desired;
    # only `status.replicas` counts old and new together. An absent count reads 0.
    old_pods = 0 if deploy.daemonset else max(deploy.replicas - updated, 0)
    rolled_out = (
        not stale
        and updated == desired
        and ready == desired
        and available == desired
        and not old_pods
    )

    restarts, recent = 0, []
    for cs in (c for pod in pods for c in pod.containers):
        restarts += cs.count
        if not cs.count:
            continue
        age = seconds_since(cs.restarted_at, now)
        # An unreadable restart time counts as RECENT: reading unknown as long ago would fail
        # open.
        if age is None:
            recent.append(
                f"{cs.where} restarted at an unreadable time ({cs.restarted_at!r})"
            )
        elif age < RECENT_RESTART_SECONDS:
            recent.append(f"{cs.where} restarted {int(age)}s ago")

    line = f"{service}: {ready}/{desired} ready, {updated} updated, restarts={restarts}"
    if stale:
        line += " — spec changed, rollout not observed yet"
    elif not rolled_out:
        line += " — rollout incomplete"
        if old_pods:
            line += f" ({old_pods} old pod(s) still running)"
    if recent:
        line += f" — RECENT RESTART: {'; '.join(recent)}"
    if recent:
        return line, PROBE_FAILED
    return line, PROBE_OK if rolled_out else PROBE_ROLLING
