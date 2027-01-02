"""The soak Job: after revision R rolls out, fail on any restart or alert in the services R changed.

`docs/deploy/flux-deploy-plane.md`, *The soak Job*, is the operator's view.
The Job runs in `flux-system`, once per promoted revision R, and its exit is the verdict that
notification-controller posts as `flux/soak`. In order, it:

1. checks that the OCIRepository `homelab` holds R, by the origin key C6 names, and takes T0
   as the earliest of four stamps: kube-state-metrics' last report of another revision for
   `homelab` before R's artifact, source-controller's first `NewArtifact` Event naming the
   artifact, the artifact's `lastUpdateTime`, and its own pod's creation. A restart re-stamps
   the artifact and the Event is often dropped, so the Prometheus record usually decides;
2. computes C2's changed set between `last-good`'s `digests.json` and R's, through the one
   `changed_set` function, and exits 0 at once when the set names no service. source-controller
   verifies both artifacts' cosign signatures against the `promote` workflow's identity, so this
   script verifies none. An unverified, unread or malformed file widens the scope to the fleet;
3. waits until every Kustomization in the set reads Ready with `lastAppliedOriginRevision`
   naming R, and fails naming each one still pending at the deadline. Once only dependents are
   pending, it stops waiting for each one that was failing before R (`soak_prior.py`) and prints
   it as advisory. A dependent is in the set through its `dependsOn` chain alone.
   It prints the pending names whenever they change. Each poll takes the set from a fresh
   list and also waits on the root, because that list settles only once the root has applied
   and pruned R's Kustomizations. Each poll re-runs step 1's check, so the Job exits 1 once
   `homelab` names another revision. Until the deadline, steps 1 to 3 retry an artifact with no
   origin key, which a source-controller rollout leaves. In every step, API server and
   Prometheus reads retry a 429, a 5xx, a dropped or cut-off answer, a timeout or a temporary
   DNS failure until a deadline; any other 4xx fails;
4. waits W past the later of two times, the latest first Ready among the pods R created and the
   latest Ready among the Kustomizations R changed directly, then fails on a restart after
   a pod's first Ready, on a pod it cannot map or order, and on a critical or `verify="true"`
   alert activated after T0. A pod with no series of its own whose workload maps to a service
   outside the scope is printed as advisory instead. A restart counts for a container or a native sidecar (an
   initContainer with `restartPolicy: Always`), never for a plain init container's retries.
   An alert already pending or firing at T0 is printed as advisory too, and so is a restart of a
   container that was crash-looping before T0 and that R left as it was (`soak_prior.py`);
5. passes at W when no such alert is pending. Otherwise it reads the alerts every poll until
   one fires, none is pending or `wait_limit` is reached, then judges the pods once more.

A pass that judged a service names the judged services, then prints one `event=deploy` logfmt
line naming them, the deploy annotation. A pass that judged none prints no such line. A failure
prints that line with `result=fail` and `duration_s`, writes
`failed-services: <service>,...` to the termination message and exits 1. A soak that ends
because `homelab` left R exits 1 too, and prints no such line, because R did not fail. Every read is
`soak_reads.py`'s, whose connections go through `flux_job_connect.open_url`, which the Job
census requires.

Run: python3 flux_soak.py --revision <R> --services services.json ... (the Job's command)
"""

import argparse
import hashlib
import io
import json
import os
import sys
import tarfile
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from changed_set import ROOT, changed_set  # pyright: ignore[reportMissingImports]  # the Job stages each beside this file
from k8s_conditions import NO_CONDITION, ConditionStatus, parse_conditions  # pyright: ignore[reportMissingImports]
from deploy_event import deploy_event
from soak_pods import (
    UNMAPPED,
    WORKLOADS,
    WorkloadPod,
    controller_of,
    judged_pods,
    long_running_statuses,
    restart_counts,
    samples_by_pod,
    sidecar_names,
)
from soak_prior import failing_before, prior_loop
from soak_reads import (
    Reads,
    SoakError,
    SupersededError,
    TransientError,
    live_reads,
    parse_time,
)
from soak_stores import FLUX_NAMESPACE, first_store, stored_after, stores
from tag_kinds import split_kind  # pyright: ignore[reportMissingImports]

TERMINATION_LOG = "/dev/termination-log"
KUSTOMIZATIONS = (
    f"/apis/kustomize.toolkit.fluxcd.io/v1/namespaces/{FLUX_NAMESPACE}/kustomizations"
)
OCIREPOSITORIES = (
    f"/apis/source.toolkit.fluxcd.io/v1/namespaces/{FLUX_NAMESPACE}/ocirepositories"
)
# The OCIRepository that follows `prod`, and the one that follows `last-good`, the base.
SOURCE, BASE_SOURCE = "homelab", "last-good"
# `.status.artifact.revision` is `prod@sha256:<digest>` and names no commit, so a check against it
# never matches R.
ORIGIN_KEY = "org.opencontainers.image.revision"
NEW_ARTIFACTS = (
    f"/api/v1/namespaces/{FLUX_NAMESPACE}/events?fieldSelector=reason%3DNewArtifact,"
    f"involvedObject.kind%3DOCIRepository,involvedObject.name%3D{SOURCE}"
)
# How far before the earlier of the artifact's last store and this pod's creation the read of
# `homelab`'s stores reaches, so it holds the report of the revision before R's.
STORES_LOOKBACK_SECONDS = 3600
DIGESTS_FILE = "digests.json"
SOAK = "soak"
# How long a fault takes to show as a pending alert: a scrape, and one evaluation each of a
# recording rule and the alert that reads it.
# DECIDED: W is this alone, by the operator, with no rule's `for:` in it. The accepted cost: a
# fault that starts after W pages but does not stop the deploy (ADR-0012).
SCRAPE_AND_EVAL_SECONDS = 90
POLL_SECONDS = 15
# Both alert legs read through the filter of the C7 health gate, less the rules
# labelled `soak="false"`, which page but judge no revision; `soak.longest_for` must skip the same.
ALERT_FILTER = 'shadow!="true",soak!="false",alertname!="Watchdog"'


def retry_transient[T](reads: Reads, deadline: float, read: Callable[[], T]) -> T:
    """`read()`, re-run every poll while it raises TransientError until `deadline`.

    Raises:
        SoakError: `read` failed for another reason, or was still failing at `deadline`.
    """
    while True:
        try:
            return read()
        except TransientError as err:
            if reads.clock() >= deadline:
                raise SoakError(f"{err}, still failing at the deadline") from err
            print(f"soak: {err}; retrying", file=sys.stderr)
        reads.sleep(POLL_SECONDS)


def origin(revision: str) -> str:
    return f"master@sha1:{revision}"


@dataclass(frozen=True)
class Inputs:
    """What the renderer passes the Job.

    Attributes:
        revision: R's commit SHA.
        services: each flux-owned service's longest critical or `verify="true"` `for:`, in
            seconds, and the namespaces its tag renders into.
        stabilise_seconds: `k8s_rollout_stabilise_seconds`, the least `for:` a pending alert's
            wait allows.
        scrape_seconds: kube-state-metrics' scrape interval.
        wait_seconds: how long the Kustomization wait runs before it fails.
        own_pod: this Job's pod name, whose creation bounds T0 and which is never judged.
    """

    revision: str
    services: Mapping[str, Mapping]
    stabilise_seconds: int
    scrape_seconds: int
    wait_seconds: int
    own_pod: str = ""


@dataclass(frozen=True)
class Artifact:
    """`homelab`'s artifact once it holds R: its `prod@sha256:` revision and its last store."""

    revision: str
    stored: float


@dataclass(frozen=True)
class Scope:
    """What R changed.

    Attributes:
        kustomizations: the changed set, less the soak itself.
        dependents: those of `kustomizations` that R changed only through their `dependsOn` chain.
        services: the flux-owned services `kustomizations` belong to.
        widened: why the scope is the whole fleet, or "".
    """

    kustomizations: frozenset[str]
    dependents: frozenset[str]
    services: frozenset[str]
    widened: str = ""


@dataclass
class Verdict:
    """What the soak found.

    Attributes:
        failures: each failing service and why.
        advisories: the faults that predate R, which fail nothing. The keys are an ordered set.
        judged: on a judged run, the services judged.
        window: on a judged run, how long after T0 the soak last read the alerts.
    """

    failures: list[tuple[str, str]] = field(default_factory=list)
    advisories: dict[str, None] = field(default_factory=dict)
    judged: list[str] = field(default_factory=list)
    window: float = 0.0

    def fail(self, service: str, why: str) -> None:
        self.failures.append((service, why))

    def services(self) -> list[str]:
        return sorted({service for service, _ in self.failures})


def _true(obj: Mapping, kind: str) -> bool:
    return parse_conditions(obj).get(kind, NO_CONDITION).status is ConditionStatus.TRUE


def anchor(source: Mapping, revision: str) -> Artifact:
    """`source`'s artifact once it names R.

    Raises:
        TransientError: it names no revision yet.
        SupersededError: it names another one.
    """
    artifact = (source.get("status") or {}).get("artifact") or {}
    named = (artifact.get("metadata") or {}).get(ORIGIN_KEY)
    if named is None:
        raise TransientError(f"OCIRepository {SOURCE}'s artifact names no origin")
    if named != origin(revision):
        raise SupersededError(
            f"OCIRepository {SOURCE} holds {named!r}, not {origin(revision)}; "
            "an operator reset or a newer promotion moved it"
        )
    return Artifact(artifact["revision"], parse_time(artifact["lastUpdateTime"]))


def read_digests(reads: Reads, source: Mapping) -> tuple[object, str]:
    """`source`'s verified `digests.json`, or None and why it could not be used."""
    name = source.get("metadata", {}).get("name")
    generation = source.get("metadata", {}).get("generation")
    status = source.get("status") or {}
    artifact = status.get("artifact") or {}
    if not (_true(source, "Ready") and _true(source, "SourceVerified")):
        return None, f"OCIRepository {name} is not Ready with a verified signature"
    if status.get("observedGeneration") != generation:
        return None, f"OCIRepository {name} has not observed its own spec"
    try:
        data = reads.fetch(artifact["url"])
    except (KeyError, SoakError) as err:
        return None, f"OCIRepository {name}'s artifact could not be read: {err}"
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != artifact.get("digest"):
        return None, f"OCIRepository {name}'s artifact does not match its digest"
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            member = next(
                m for m in tar.getmembers() if m.name.lstrip("./") == DIGESTS_FILE
            )
            file = tar.extractfile(member)
            return json.loads(file.read() if file else b""), ""
    except StopIteration, tarfile.TarError, OSError, ValueError:
        return None, f"OCIRepository {name}'s artifact holds no readable {DIGESTS_FILE}"


def read_both_digests(
    reads: Reads, inputs: Inputs, sources: Mapping[str, Mapping]
) -> tuple[object, object, str]:
    """R's and the base's `digests.json`, either one None, and why it cannot be used."""
    new, new_why = read_digests(reads, sources[SOURCE])
    base = sources.get(BASE_SOURCE)
    if base is None:
        old, old_why = None, f"OCIRepository {BASE_SOURCE} does not exist"
    elif (((base.get("status") or {}).get("artifact") or {}).get("metadata") or {}).get(
        ORIGIN_KEY
    ) == origin(inputs.revision):
        # `settle` moved `last-good` to R before this read, so R against itself would read empty and
        # pass a soak that judged nothing.
        old, old_why = None, f"OCIRepository {BASE_SOURCE} already names R"
    else:
        old, old_why = read_digests(reads, base)
    return new, old, new_why or old_why


def scope_of(inputs: Inputs, digests: tuple, kustomizations: list) -> Scope:
    """The Kustomizations and services R changed, widening to the fleet when a file fails."""
    depends_on = {
        k["metadata"]["name"]: [d["name"] for d in k["spec"].get("dependsOn") or []]
        for k in kustomizations
    }
    suspended = {
        k["metadata"]["name"] for k in kustomizations if k["spec"].get("suspend")
    }
    new, old, unread = digests
    changed = changed_set(new, old, depends_on, suspended)
    names = changed.names - {SOAK}
    services = {split_kind(name)[0] for name in names} & set(inputs.services)
    return Scope(frozenset(names), names - changed.direct, frozenset(services), unread)


def pending(kustomizations: list, names: Iterable[str], revision: str) -> list[str]:
    """Each of `names` that does not read Ready with its last apply at R."""
    live = {k["metadata"]["name"]: k for k in kustomizations}
    return sorted(
        name
        for name in names
        if not (
            name in live
            and _true(live[name], "Ready")
            and (live[name].get("status") or {}).get("lastAppliedOriginRevision")
            == origin(revision)
        )
    )


def read_sources(reads: Reads, revision: str) -> tuple[dict, Artifact]:
    """The OCIRepositories and `homelab`'s artifact, once it holds R; SoakError otherwise."""
    sources = {s["metadata"]["name"]: s for s in reads.api(OCIREPOSITORIES)["items"]}
    if SOURCE not in sources:
        raise SoakError(f"OCIRepository {SOURCE} does not exist")
    return sources, anchor(sources[SOURCE], revision)


def bound_t0(
    reads: Reads, inputs: Inputs, artifact: Artifact, deadline: float
) -> float:
    """T0: the earliest of R's first store, as two records date it, and the two later stamps.

    A source-controller restart re-stamps the artifact, and kustomize-controller may create R's
    pods before this one, so either record of the first store is T0 whenever it survives.
    A transient read is retried until `deadline`.
    """
    path = f"/api/v1/namespaces/{FLUX_NAMESPACE}/pods"
    pods = retry_transient(reads, deadline, lambda: reads.api(path))["items"]
    own = [p["metadata"] for p in pods if p["metadata"]["name"] == inputs.own_pod]
    events = retry_transient(reads, deadline, lambda: reads.api(NEW_ARTIFACTS))["items"]
    stamps = [artifact.stored, *(parse_time(meta["creationTimestamp"]) for meta in own)]
    reach = int(reads.clock() - min(stamps)) + STORES_LOOKBACK_SECONDS
    reports = retry_transient(
        reads, deadline, lambda: reads.query(f"{stores(SOURCE)}[{reach}s]", None)
    )
    found = [
        first_store(events, artifact.revision),
        stored_after(reports, artifact.revision, 2 * inputs.scrape_seconds),
    ]
    return min([*stamps, *(at for at in found if at is not None)])


def last_applied(kustomizations: list, names: Iterable[str]) -> list[float]:
    """When each of `names` last turned Ready, less those that report no time."""
    wanted = set(names)
    stamps = [
        parse_conditions(k).get("Ready", NO_CONDITION).last_transition
        for k in kustomizations
        if k["metadata"]["name"] in wanted
    ]
    return [parse_time(stamp) for stamp in stamps if stamp]


def await_ready(
    reads: Reads,
    inputs: Inputs,
    digests: tuple,
    deadline: float,
    failing: Callable[[Collection[str]], frozenset[str]],
) -> tuple[Scope, list[str], list[float]]:
    """The settled scope, once it and the root all read Ready at R, less the excused names.

    The second value lists the excused: each dependent that does not read Ready at R and was
    failing before R. `promote.py verify` excuses a dependent by its status on `prod`'s commit
    alone, so this rule is the stricter one. Neither excuses a name whose own footprint R moved.

    The third value holds `last_applied` for each name R changed directly. A dependent is left
    out, because R changed nothing in it that an alert could report.

    `digests.json` keys no reserved-suffix name, so the live list decides those. It holds a
    name R removes until the root prunes it and lacks a name R adds until the root applies
    it, so a scope is final only once the root reads Ready at R.

    Args:
        failing: those of the names it is given that were failing before R. It is called at most
            once, when only dependents are pending.

    Raises:
        SoakError: the deadline passed, or `homelab` stopped holding R.
    """
    logged: list[str] = []
    prior: frozenset[str] | None = None
    while True:
        kustomizations = retry_transient(
            reads, deadline, lambda: reads.api(KUSTOMIZATIONS)["items"]
        )
        scope = scope_of(inputs, digests, kustomizations)
        left = pending(kustomizations, scope.kustomizations | {ROOT}, inputs.revision)
        excused: list[str] = []
        if left and scope.dependents.issuperset(left):
            if prior is None:
                prior = failing(left)
            excused = [name for name in left if name in prior]
            left = [name for name in left if name not in prior]
        if not left:
            direct = scope.kustomizations - scope.dependents
            return scope, excused, last_applied(kustomizations, direct)
        if reads.clock() >= deadline:
            raise SoakError(
                f"Kustomizations not Ready at R by the deadline: {', '.join(left)}"
            )
        if left != logged:
            print(f"soak: waiting for Ready at R: {', '.join(left)}", file=sys.stderr)
            logged = left
        # A reset moves `homelab` off R, so no Kustomization would name R; the Job ends itself
        # because the next promotion waits behind it.
        retry_transient(reads, deadline, lambda: read_sources(reads, inputs.revision))
        reads.sleep(POLL_SECONDS)


def workload_pods(
    reads: Reads,
    inputs: Inputs,
    namespaces: Iterable[str],
    t0: float,
    deadline: float,
) -> dict[tuple, WorkloadPod]:
    """Each pod created after T0 whose owner chain ends in a Deployment, DaemonSet or StatefulSet.

    A transient read is retried until `deadline`, because a k3s upgrade's API server restart can
    land after its Kustomization reads Ready.
    """

    def api(path: str) -> dict:
        return retry_transient(reads, deadline, lambda: reads.api(path))

    owners: dict[str, Mapping] = {}
    pods = {}
    for namespace in sorted(namespaces):
        for pod in api(f"/api/v1/namespaces/{namespace}/pods")["items"]:
            meta = pod["metadata"]
            if (
                meta["name"] == inputs.own_pod
                or parse_time(meta["creationTimestamp"]) < t0
            ):
                continue
            owner = controller_of(pod)
            if owner.get("kind") == "ReplicaSet":
                path = (
                    f"/apis/apps/v1/namespaces/{namespace}/replicasets/{owner['name']}"
                )
                if path not in owners:
                    # A refused read exits through SoakError rather than dropping every Deployment
                    # pod from the restart leg.
                    owners[path] = controller_of(api(path))
                owner = owners[path]
            if owner.get("kind") in WORKLOADS:
                pods[(namespace, meta["name"])] = WorkloadPod(
                    pod, owner["kind"], owner.get("name", "")
                )
    return pods


def longest_wait(inputs: Inputs, services: Iterable[str]) -> int:
    """How long the slowest rule of `services` needs to fire on a fault present from the start."""
    longest = max((inputs.services[s]["for"] for s in services), default=0)
    return max(inputs.stabilise_seconds, longest) + SCRAPE_AND_EVAL_SECONDS


def _ready_since(pod: Mapping) -> float | None:
    ready = parse_conditions(pod).get("Ready", NO_CONDITION)
    if ready.status is ConditionStatus.TRUE and ready.last_transition:
        return parse_time(ready.last_transition)
    return None


def judge_pods(
    reads: Reads,
    inputs: Inputs,
    scope: Scope,
    t0: float,
    before: dict,
    base: str,
    verdict: Verdict,
    deadline: float,
) -> None:
    """The restart legs over every in-scope pod R created, read after the wait.

    `base` is the artifact revision `last-good` held, or "" when it could not be used.
    Every read finishes before the first write to `verdict`, so a caller may retry the whole call.
    A retry must be of the whole call, because the range window is computed from the clock.
    """
    namespaces = _namespaces(inputs, scope)
    pods = workload_pods(reads, inputs, namespaces, t0, deadline)
    judged, advisory = judged_pods(reads, pods, scope.services)
    for label, service in advisory:
        print(
            f"soak: advisory: pod {label} has no homelab:pod_service:info mapping; "
            f"its workload is {service}'s, outside the scope",
            file=sys.stderr,
        )
    selector = f'namespace=~"{"|".join(sorted(namespaces))}"'
    window = f"[{int(reads.clock() - t0) + 1}s]"
    ready = samples_by_pod(
        reads.query(f"kube_pod_status_ready_time{{{selector}}}{window}", None)
    )
    scraped = samples_by_pod(
        reads.query(
            f"kube_pod_container_status_restarts_total{{{selector}}}{window}", None
        )
    )
    if any(sidecar_names(owned.pod) for owned in pods.values()):
        scraped |= samples_by_pod(
            reads.query(
                f"kube_pod_init_container_status_restarts_total{{{selector}}}{window}",
                None,
            )
        )
    gap = 2 * inputs.scrape_seconds
    failures: list[tuple[str, str]] = []
    advisories: list[str] = []
    for key, service in sorted(judged.items()):
        pod = pods[key].pod
        label = "/".join(key)
        if service == UNMAPPED:
            failures.append(
                (UNMAPPED, f"pod {label} has no homelab:pod_service:info mapping")
            )
            continue
        samples = [float(v) for _, v in ready.get(key, []) if float(v) >= t0]
        first_ready = min(samples, default=None)
        if first_ready is None and _ready_since(pod) is not None:
            failures.append(
                (service, f"pod {label} is Ready but has no Ready sample since T0")
            )
        counts = before.get(pod["metadata"].get("uid"), {})
        for status in long_running_statuses(pod):
            name = status["name"]
            times = [float(t) for t, _ in scraped.get(key + (name,), [])]
            why = _restarted(status, counts, times, first_ready, gap)
            if not why:
                continue
            why = f"container {label}/{name} {why}"
            prior = prior_loop(reads, pods[key], name, t0, base, gap)
            if prior.excused:
                advisories.append(f"{service}: {why}, but {prior.why}")
            elif prior.why:
                failures.append(
                    (
                        service,
                        f"{why}; its old pod was crash-looping too, but {prior.why}, so "
                        "the soak cannot tell the two apart",
                    )
                )
            else:
                failures.append((service, why))
    verdict.failures += failures
    verdict.advisories.update(dict.fromkeys(advisories))


def _restarted(
    status: Mapping,
    counts: Mapping[str, int],
    times: Collection[float],
    first_ready: float | None,
    gap: float,
) -> str:
    """How the container of `status` restarted since its pod was first Ready, or "".

    Args:
        counts: each container's restart count when the wait began.
        times: when kube-state-metrics reported this container.
        gap: the longest time between two reports that is no scrape gap, in seconds.
    """
    count = status.get("restartCount", 0)
    if count > counts.get(status["name"], count):
        return "restarted during the soak"
    finished = ((status.get("lastState") or {}).get("terminated") or {}).get(
        "finishedAt"
    )
    if not finished:
        return ""
    at = parse_time(finished)
    if not any(abs(t - at) <= gap for t in times):
        return (
            f"restarted at {finished}, inside a kube-state-metrics scrape gap longer "
            f"than {gap}s"
        )
    if first_ready is not None and at >= first_ready:
        return "restarted after its first Ready"
    return ""


def _namespaces(inputs: Inputs, scope: Scope) -> set[str]:
    return {
        ns for s in scope.services for ns in inputs.services[s].get("namespaces", [])
    }


def _alert_key(metric: Mapping) -> frozenset:
    # Prometheus's internal labels, the metric name among them, start with two underscores.
    return frozenset(
        (k, v)
        for k, v in metric.items()
        if not k.startswith("__") and k != "alertstate"
    )


@dataclass(frozen=True)
class Alert:
    """A gated alert on an in-scope service, firing or still pending, and when it activated.

    `prior` marks one already pending or firing at T0, which fails nothing.
    """

    service: str
    name: str
    activated: float
    firing: bool
    prior: bool


def gated_alerts(reads: Reads, scope: Scope, t0: float) -> list[Alert]:
    """Each critical or `verify="true"` alert on an in-scope service, pending or firing.

    A caller may retry the whole call. A retry must be of the whole call, because the reads are
    compared with each other.
    """
    preexisting: set[frozenset] = set()
    if reads.prometheus_start() > t0:
        # A Prometheus restart gives an alert whose `for:` is under 10 minutes a fresh
        # `activeAt`; one pending or firing at T0 is not R's doing.
        preexisting = {
            _alert_key(s["metric"])
            for s in reads.query(f"ALERTS{{{ALERT_FILTER}}}", t0)
        }
    # ALERTS_FOR_STATE holds pending alerts too, and only a firing one fails the soak.
    firing = {
        _alert_key(s["metric"])
        for s in reads.query(f'ALERTS{{alertstate="firing",{ALERT_FILTER}}}', None)
    }
    found = []
    for series in reads.query(f"ALERTS_FOR_STATE{{{ALERT_FILTER}}}", None):
        metric, activated = series["metric"], float(series["value"][1])
        if (
            metric.get("shadow") == "true"
            or metric.get("soak") == "false"
            or metric.get("alertname") == "Watchdog"
            or metric.get("service") not in scope.services
            or not (
                metric.get("severity") == "critical" or metric.get("verify") == "true"
            )
        ):
            continue
        found.append(
            Alert(
                metric["service"],
                str(metric.get("alertname")),
                activated,
                _alert_key(metric) in firing,
                activated < t0 or _alert_key(metric) in preexisting,
            )
        )
    return found


def wait_limit(
    inputs: Inputs, services: Iterable[str], ready: float, alerts: Iterable[Alert]
) -> float:
    """When the soak stops waiting for a pending alert, given the `alerts` read at W's end.

    An alert that activated after `ready` gets its service's whole hold, which can end later than
    the hold of `services` counted from `ready`.
    """
    ends = [a.activated + longest_wait(inputs, [a.service]) for a in alerts]
    return max([ready + longest_wait(inputs, services), *ends])


def next_pause(alerts: Collection[Alert], limit: float, now: float) -> float:
    """Seconds until the next read of the alerts, or 0 when `alerts` or `limit` ends the wait."""
    # DECIDED: past W the soak waits only while a gated alert is pending, by the operator. The
    # accepted cost is the one at SCRAPE_AND_EVAL_SECONDS (ADR-0012).
    if not alerts or any(alert.firing for alert in alerts):
        return 0
    return min(POLL_SECONDS, max(limit - now, 0))


def await_alerts(
    reads: Reads, read: Callable[[], list[Alert]], alerts: list[Alert], limit: float
) -> list[Alert]:
    """`alerts`, read again every poll until `next_pause` ends the wait."""
    logged: list[str] = []
    while pause := next_pause(alerts, limit, reads.clock()):
        names = sorted({f"{alert.name} on {alert.service}" for alert in alerts})
        if names != logged:
            print(f"soak: waiting on pending: {', '.join(names)}", file=sys.stderr)
            logged = names
        reads.sleep(pause)
        alerts = read()
    return alerts


def soak(reads: Reads, inputs: Inputs) -> Verdict:
    """The soak's verdict on R. Raises SoakError when it cannot reach one."""
    start = reads.clock()
    deadline = start + inputs.wait_seconds
    # A minute below the Job's `activeDeadlineSeconds`, so an outage ends in the soak's message.
    judge_deadline = deadline + longest_wait(inputs, inputs.services)
    sources, artifact = retry_transient(
        reads, deadline, lambda: read_sources(reads, inputs.revision)
    )
    digests = read_both_digests(reads, inputs, sources)
    scope = scope_of(
        inputs,
        digests,
        retry_transient(reads, deadline, lambda: reads.api(KUSTOMIZATIONS)["items"]),
    )
    if scope.widened:
        print(f"soak: scope widened to the fleet: {scope.widened}", file=sys.stderr)
    # A widened scope means `last-good` or R could not be compared, so it vouches for nothing.
    base = (
        "" if scope.widened else sources[BASE_SOURCE]["status"]["artifact"]["revision"]
    )

    def failing(names: Collection[str]) -> frozenset[str]:
        t0 = bound_t0(reads, inputs, artifact, deadline)
        return retry_transient(
            reads, deadline, lambda: failing_before(reads, names, t0, base)
        )

    verdict = Verdict()
    applied: list[float] = []
    if scope.services:
        scope, excused, applied = await_ready(reads, inputs, digests, deadline, failing)
        verdict.advisories.update(
            (f"Kustomization {name} is not Ready, and was failing before R", None)
            for name in excused
        )
    if not scope.services:
        print("soak: R changes no service; nothing to judge")
        return verdict
    t0 = bound_t0(reads, inputs, artifact, judge_deadline)
    namespaces = _namespaces(inputs, scope)
    first = workload_pods(reads, inputs, namespaces, t0, judge_deadline)
    before = {
        owned.pod["metadata"].get("uid"): restart_counts(owned.pod)
        for owned in first.values()
    }
    judged, _ = retry_transient(
        reads, judge_deadline, lambda: judged_pods(reads, first, scope.services)
    )
    readies = [
        since for key in judged if (since := _ready_since(first[key].pod)) is not None
    ]
    ready = max([t0, *applied, *readies])
    until = ready + SCRAPE_AND_EVAL_SECONDS
    if until > reads.clock():
        reads.sleep(until - reads.clock())
    verdict.judged = sorted(scope.services)

    def read_alerts() -> list[Alert]:
        def read() -> list[Alert]:
            verdict.window = reads.clock() - t0
            return gated_alerts(reads, scope, t0)

        found = retry_transient(reads, judge_deadline, read)
        verdict.advisories.update(
            (f"{a.service}: alert {a.name} was active before R", None)
            for a in found
            if a.prior
        )
        return [a for a in found if not a.prior]

    def judge_restarts() -> None:
        retry_transient(
            reads,
            judge_deadline,
            lambda: judge_pods(
                reads, inputs, scope, t0, before, base, verdict, judge_deadline
            ),
        )

    alerts = read_alerts()
    judge_restarts()
    limit = min(wait_limit(inputs, scope.services, ready, alerts), judge_deadline)
    if not verdict.failures and next_pause(alerts, limit, reads.clock()):
        alerts = await_alerts(reads, read_alerts, alerts, limit)
        judge_restarts()
    for alert in alerts:
        if alert.firing:
            verdict.fail(alert.service, f"alert {alert.name} fired after T0")
    return verdict


def main(argv: list[str] | None = None, reads: Reads | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--revision", required=True)
    parser.add_argument("--services", required=True, type=Path)
    parser.add_argument("--stabilise-seconds", required=True, type=int)
    parser.add_argument("--scrape-seconds", required=True, type=int)
    parser.add_argument("--wait-seconds", required=True, type=int)
    parser.add_argument("--prometheus", required=True)
    parser.add_argument("--termination-log", default=TERMINATION_LOG, type=Path)
    args = parser.parse_args(argv)
    inputs = Inputs(
        revision=args.revision,
        services=json.loads(args.services.read_text()),
        stabilise_seconds=args.stabilise_seconds,
        scrape_seconds=args.scrape_seconds,
        wait_seconds=args.wait_seconds,
        own_pod=os.environ.get("HOSTNAME", ""),
    )
    started = time.monotonic()
    try:
        verdict = soak(reads or live_reads(args.prometheus), inputs)
    except SoakError as err:
        print(f"soak: {err}", file=sys.stderr)
        args.termination_log.write_text(f"error: {err}\n")
        if not isinstance(err, SupersededError):
            took = time.monotonic() - started
            print(deploy_event("flux", inputs.revision, "fail", duration_s=took))
        return 1
    for advisory in verdict.advisories:
        print(f"soak: advisory: {advisory}", file=sys.stderr)
    if not verdict.failures:
        if verdict.judged:
            # A judged pass names what it judged, so its log never reads like a missing one.
            print(
                f"soak: {inputs.revision[:8]} judged {', '.join(verdict.judged)} over "
                f"{verdict.window:.0f}s; pass"
            )
            # `observability_deploy_annotation_expr` reads this line from Loki.
            judged = ",".join(verdict.judged)
            print(deploy_event(judged, inputs.revision), flush=True)
        return 0
    for service, why in verdict.failures:
        print(f"soak: {service}: {why}", file=sys.stderr)
    # The failure's annotation names the failed services.
    took = time.monotonic() - started
    services = ",".join(verdict.services())
    print(deploy_event(services, inputs.revision, "fail", duration_s=took))
    args.termination_log.write_text(f"failed-services: {services}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
