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
   naming R, and fails naming each one still pending at the deadline.
   It prints the pending names whenever they change. Each poll takes the set from a fresh
   list and also waits on the root, because that list settles only once the root has applied
   and pruned R's Kustomizations. Each poll re-runs step 1's check, so the Job exits 1 once
   `homelab` names another revision. Until the deadline, steps 1 to 3 retry an artifact with no
   origin key, which a source-controller rollout leaves. In every step, API server and
   Prometheus reads retry a 429, a 5xx, a dropped or cut-off answer, a timeout or a temporary
   DNS failure until a deadline; any other 4xx fails;
4. waits W past the latest first Ready among the pods R created, then fails on a restart after
   a pod's first Ready, on a pod it cannot map or order, and on a critical or `verify="true"`
   alert activated after T0. A pod with no series of its own whose workload maps to a service
   outside the scope is printed as advisory instead. A restart counts for a container or a native sidecar (an
   initContainer with `restartPolicy: Always`), never for a plain init container's retries.

A pass prints the services it judged, then one `event=deploy` logfmt line, the cluster's deploy
annotation. A failure prints the same line with `result=fail` and `duration_s`, writes
`failed-services: <service>,...` to the termination message and exits 1. Every read is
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
from collections.abc import Callable, Iterable, Mapping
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
from soak_reads import Reads, SoakError, TransientError, live_reads, parse_time
from soak_stores import first_store, stored_after
from tag_kinds import split_kind  # pyright: ignore[reportMissingImports]

TERMINATION_LOG = "/dev/termination-log"
FLUX_NAMESPACE = "flux-system"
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
# kube-state-metrics' series for `homelab`, one per artifact revision it has reported.
STORES = (
    'gotk_resource_info{customresource_kind="OCIRepository",'
    f'exported_namespace="{FLUX_NAMESPACE}",name="{SOURCE}"}}'
)
# How far before the earlier of the artifact's last store and this pod's creation the read of
# STORES reaches, so it holds the report of the revision before R's.
STORES_LOOKBACK_SECONDS = 3600
DIGESTS_FILE = "digests.json"
SOAK = "soak"
# What W adds to the longest `for:`: a kube-state-metrics scrape, and one evaluation each of a
# recording rule and the alert that reads it.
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
        stabilise_seconds: `k8s_rollout_stabilise_seconds`, the floor of W.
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
    kustomizations: frozenset[str]
    services: frozenset[str]
    widened: str = ""


@dataclass
class Verdict:
    """The failures, and on a judged run the services judged and the seconds from T0 to W's end."""

    failures: list[tuple[str, str]] = field(default_factory=list)
    judged: list[str] = field(default_factory=list)
    window: float = 0.0

    def fail(self, service: str, why: str) -> None:
        self.failures.append((service, why))

    def services(self) -> list[str]:
        return sorted({service for service, _ in self.failures})


def _true(obj: Mapping, kind: str) -> bool:
    return parse_conditions(obj).get(kind, NO_CONDITION).status is ConditionStatus.TRUE


def anchor(source: Mapping, revision: str) -> Artifact:
    """`source`'s artifact once it names R; TransientError while it names none, else SoakError."""
    artifact = (source.get("status") or {}).get("artifact") or {}
    named = (artifact.get("metadata") or {}).get(ORIGIN_KEY)
    if named is None:
        raise TransientError(f"OCIRepository {SOURCE}'s artifact names no origin")
    if named != origin(revision):
        raise SoakError(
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
    return Scope(frozenset(names), frozenset(services), unread)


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


def bound_t0(reads: Reads, inputs: Inputs, artifact: Artifact) -> float:
    """T0: the earliest of R's first store, as two records date it, and the two later stamps.

    A source-controller restart re-stamps the artifact, and kustomize-controller may create R's
    pods before this one, so either record of the first store is T0 whenever it survives.
    """
    path = f"/api/v1/namespaces/{FLUX_NAMESPACE}/pods"
    deadline = reads.clock() + inputs.wait_seconds
    pods = retry_transient(reads, deadline, lambda: reads.api(path))["items"]
    own = [p["metadata"] for p in pods if p["metadata"]["name"] == inputs.own_pod]
    events = retry_transient(reads, deadline, lambda: reads.api(NEW_ARTIFACTS))["items"]
    stamps = [artifact.stored, *(parse_time(meta["creationTimestamp"]) for meta in own)]
    reach = int(reads.clock() - min(stamps)) + STORES_LOOKBACK_SECONDS
    reports = retry_transient(
        reads, deadline, lambda: reads.query(f"{STORES}[{reach}s]", None)
    )
    found = [
        first_store(events, artifact.revision),
        stored_after(reports, artifact.revision, 2 * inputs.scrape_seconds),
    ]
    return min([*stamps, *(at for at in found if at is not None)])


def await_ready(reads: Reads, inputs: Inputs, digests: tuple, deadline: float) -> Scope:
    """The settled scope, once it and the root all read Ready at R.

    `digests.json` keys no reserved-suffix name, so the live list decides those. It holds a
    name R removes until the root prunes it and lacks a name R adds until the root applies
    it, so a scope is final only once the root reads Ready at R.

    Raises:
        SoakError: the deadline passed, or `homelab` stopped holding R.
    """
    logged: list[str] = []
    while True:
        kustomizations = retry_transient(
            reads, deadline, lambda: reads.api(KUSTOMIZATIONS)["items"]
        )
        scope = scope_of(inputs, digests, kustomizations)
        left = pending(kustomizations, scope.kustomizations | {ROOT}, inputs.revision)
        if not left:
            return scope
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
    reads: Reads, inputs: Inputs, namespaces: Iterable[str], t0: float
) -> dict[tuple, WorkloadPod]:
    """Each pod created after T0 whose owner chain ends in a Deployment, DaemonSet or StatefulSet.

    A transient read is retried for up to `inputs.wait_seconds`, because a k3s upgrade's API
    server restart can land after its Kustomization reads Ready.
    """
    deadline = reads.clock() + inputs.wait_seconds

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


def wait_seconds(inputs: Inputs, services: Iterable[str]) -> int:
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
    verdict: Verdict,
) -> None:
    """The restart legs over every in-scope pod R created, read after the wait.

    Every read finishes before the first `verdict.fail`, so a caller may retry the whole call.
    A retry must be of the whole call, because the range window is computed from the clock.
    """
    namespaces = _namespaces(inputs, scope)
    pods = workload_pods(reads, inputs, namespaces, t0)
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
    for key, service in sorted(judged.items()):
        pod = pods[key].pod
        label = "/".join(key)
        if service == UNMAPPED:
            verdict.fail(
                UNMAPPED, f"pod {label} has no homelab:pod_service:info mapping"
            )
            continue
        samples = [float(v) for _, v in ready.get(key, []) if float(v) >= t0]
        first_ready = min(samples, default=None)
        if first_ready is None and _ready_since(pod) is not None:
            verdict.fail(
                service, f"pod {label} is Ready but has no Ready sample since T0"
            )
        counts = before.get(pod["metadata"].get("uid"), {})
        for status in long_running_statuses(pod):
            name = status["name"]
            if status.get("restartCount", 0) > counts.get(
                name, status.get("restartCount", 0)
            ):
                verdict.fail(
                    service, f"container {label}/{name} restarted during the soak"
                )
                continue
            finished = ((status.get("lastState") or {}).get("terminated") or {}).get(
                "finishedAt"
            )
            if not finished:
                continue
            at = parse_time(finished)
            times = [float(t) for t, _ in scraped.get(key + (name,), [])]
            if not any(abs(t - at) <= gap for t in times):
                verdict.fail(
                    service,
                    f"container {label}/{name} restarted at {finished}, inside a "
                    f"kube-state-metrics scrape gap longer than {gap}s",
                )
            elif first_ready is not None and at >= first_ready:
                verdict.fail(
                    service, f"container {label}/{name} restarted after its first Ready"
                )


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


def judge_alerts(reads: Reads, scope: Scope, t0: float, verdict: Verdict) -> None:
    """A critical or `verify="true"` alert on an in-scope service, activated after T0.

    Every read finishes before the first `verdict.fail`, so a caller may retry the whole call.
    A retry must be of the whole call, because the reads are compared with each other.
    """
    preexisting: set[frozenset] = set()
    if reads.prometheus_start() > t0:
        # A rule with no `for:` re-activates with a fresh `activeAt` on a Prometheus restart; one
        # firing at T0 is not R's doing.
        preexisting = {
            _alert_key(s["metric"])
            for s in reads.query(
                f'last_over_time(ALERTS{{alertstate="firing",{ALERT_FILTER}}}[5m])', t0
            )
        }
    # ALERTS_FOR_STATE holds pending alerts too, and only a firing one fails the soak.
    firing = {
        _alert_key(s["metric"])
        for s in reads.query(f'ALERTS{{alertstate="firing",{ALERT_FILTER}}}', None)
    }
    for series in reads.query(f"ALERTS_FOR_STATE{{{ALERT_FILTER}}}", None):
        metric = series["metric"]
        if (
            _alert_key(metric) not in firing
            or metric.get("shadow") == "true"
            or metric.get("soak") == "false"
            or metric.get("alertname") == "Watchdog"
            or metric.get("service") not in scope.services
            or not (
                metric.get("severity") == "critical" or metric.get("verify") == "true"
            )
            or float(series["value"][1]) < t0
            or _alert_key(metric) in preexisting
        ):
            continue
        verdict.fail(
            metric["service"], f"alert {metric.get('alertname')} fired after T0"
        )


def soak(reads: Reads, inputs: Inputs) -> Verdict:
    """The soak's verdict on R. Raises SoakError when it cannot reach one."""
    start = reads.clock()
    deadline = start + inputs.wait_seconds
    # A minute below the Job's `activeDeadlineSeconds`, so an outage ends in the soak's message.
    judge_deadline = deadline + wait_seconds(inputs, inputs.services)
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
    verdict = Verdict()
    if scope.services:
        scope = await_ready(reads, inputs, digests, deadline)
    if not scope.services:
        print("soak: R changes no service; nothing to judge")
        return verdict
    t0 = bound_t0(reads, inputs, artifact)
    namespaces = _namespaces(inputs, scope)
    first = workload_pods(reads, inputs, namespaces, t0)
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
    until = max(readies, default=t0) + wait_seconds(inputs, scope.services)
    if until > reads.clock():
        reads.sleep(until - reads.clock())
    verdict.judged, verdict.window = sorted(scope.services), until - t0
    retry_transient(
        reads,
        judge_deadline,
        lambda: judge_pods(reads, inputs, scope, t0, before, verdict),
    )
    retry_transient(
        reads, judge_deadline, lambda: judge_alerts(reads, scope, t0, verdict)
    )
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
        took = time.monotonic() - started
        print(
            deploy_event(
                "flux", inputs.revision, "fail", duration_s=took, source="flux"
            )
        )
        return 1
    if not verdict.failures:
        if verdict.judged:
            # A judged pass names what it judged, so its log never reads like a missing one.
            print(
                f"soak: {inputs.revision[:8]} judged {', '.join(verdict.judged)} over "
                f"{verdict.window:.0f}s; pass"
            )
        # `observability_flux_deploy_annotation_expr` reads this line from Loki.
        print(deploy_event("flux", inputs.revision, source="flux"), flush=True)
        return 0
    for service, why in verdict.failures:
        print(f"soak: {service}: {why}", file=sys.stderr)
    # The failure's annotation names the failed services.
    took = time.monotonic() - started
    services = ",".join(verdict.services())
    print(
        deploy_event(services, inputs.revision, "fail", duration_s=took, source="flux")
    )
    args.termination_log.write_text(f"failed-services: {services}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
