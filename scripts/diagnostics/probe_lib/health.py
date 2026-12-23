"""`probe.py health <svc>` — the post-deploy gate, from a deploy tag to a per-workload verdict.

  - `health_kubectl.py` — the kubectl argument builders
  - `health_rollout.py` — `format_k8s_health`, the Deployment/DaemonSet verdict, and the
    `Workload` and `Pod` records it reads
  - `health_cronjob.py` — `format_cronjob_health`, the CronJob verdict
  - `health_docker.py`  — the Pi's Docker containers and the ClusterIP lookups
  - `health_vendored.py` — the workloads a role's vendored upstream files declare
  - `health_alerts.py`  — the alert plane: firing alerts and ingress probes (C7)
  - `health_plumbing.py` — the CoreDNS and Longhorn StorageClass checks keyed by tag (H1)
  - `health_backup_targets.py` — the `longhorn-backup` verdict: the BackupTargets (H1.7b)
  - `health_render.py` — the entries and the role render the workload resolution and alert plane share

What stays here is the part that needs all of them: resolving a deploy tag to the workloads the
role's rendered manifests declare, fetching each one, and rolling the per-workload verdicts up
into the line `land_lib/health_gate.py` reads.

The gate exits 0 only when the workload is fully rolled out AND nothing restarted recently,
and then only when the tag's plumbing check and the alert plane agree (`_with_alert_plane`).
Both rollout halves are load-bearing, and each one's reasoning sits with its function. A
role with no Deployment/DaemonSet/StatefulSet but a CronJob (configarr, pi-peer-backup) is
gated the same way on its most recent Job instead — see health_cronjob.format_cronjob_health.

WHAT "NOT FOUND" IS ALLOWED TO MEAN. This paragraph is the canonical statement of the rule, and
the three helper modules point back at it rather than restating it. `land_lib/health_gate.py`
grades an exit of `PROBE_NOT_APPLICABLE` (3, `PROBE-VERDICT: skip`) as `skipped`, which does not
fail the deploy verdict. Which absences may exit 3 is positional, not a property of any one
message:

  - a name GUESSED from the deploy tag, absent from the cluster, may skip: the guess only ever
    meant "maybe this tag names a workload", and a miss lets the `--docker` fallback try the Pi.
  - a name RESOLVED from the role's own rendered manifests, absent from the cluster, must NOT
    skip: the manifests say that object should exist, so its absence is a failed deploy.

Every exit code across the four modules is written to that rule, and the `test_probe_health*.py`
suites assert each absence lands on the intended side of it. A failed deploy that exits 3 would
let `land.sh` print `VERDICT: settled` for a deploy whose health gate never ran.
"""

import argparse
import enum
import functools
import json
import shlex
import subprocess
from collections.abc import Callable, Collection, Container, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

import sys as _sys


from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core
from lib import observability
from lib.inventory_lists import PI_HOST
from diagnostics.probe_lib import health_alerts, health_checkout, health_plumbing
from diagnostics.probe_lib import health_backup_targets, health_cronjob
from diagnostics.probe_lib.health_render import entries as _entries
from diagnostics.probe_lib.health_render import rendered_docs
from diagnostics.probe_lib.health_cronjob import (
    declared_schedule_gated,
    declared_suspended,
    format_cronjob_health,
    format_schedule_gated,
    format_suspended,
    latest_owned_job,
)
from diagnostics.probe_lib.health_docker import (
    declared_on_pi,
    format_health,
    inspect_argv,
)
from diagnostics.probe_lib.health_kubectl import (
    WORKLOAD_KINDS,
    k8s_cronjob_args,
    k8s_deploy_args,
    k8s_job_pods_args,
    k8s_jobs_args,
    k8s_kustomization_args,
    k8s_pods_args,
)
from diagnostics.probe_lib.health_rollout import (
    Pod,
    Workload,
    format_k8s_health,
    parse_pods,
)
from diagnostics.probe_lib.health_vendored import (
    require_a_vendored_workload,
    vendored_targets,
)

from lib.exit_codes import PROBE_NOT_APPLICABLE, PROBE_UNREADABLE
from lib.json_types import JsonObject
from lib.kubectl import (
    CLUSTER_NODES,
    DEFAULT_CLUSTER,
    DEFAULT_TOOLS,
    Tools,
    cluster_refusal,
    kubectl,
    served_cluster,
)
from lib.repo_paths import K8S_ROLES
from lib.ssh import ssh_argv


def _role_kind_targets(
    role: str,
    default_namespace: str,
    kinds: Collection[str],
    roles_dir: Path = K8S_ROLES,
) -> list[tuple[str, str, str]] | None:
    """[(namespace, kind, name)] for every doc of `role`'s manifests whose kind is in `kinds`.

    Shared by role_workload_targets (Deployment/DaemonSet/StatefulSet) and
    role_cronjob_targets (CronJob) — same render, same "not a k8s role this can resolve"
    contract, different kind set.

    None when `role` is not a k8s role this can resolve — then the caller falls back to
    probing the tag name itself, which is what lets `--docker` pick up a Pi service.

    The rendered manifests are the only source that cannot drift from what a deploy applies, so
    this reuses validate.render_lib.k8s' own render machinery rather than a second renderer or a
    hand-written role->workload table. `namespace` comes from each object's own metadata,
    falling back to `default_namespace` for the majority that omit it — the same rule
    `kubectl apply -f` follows. The objects of the role's vendored files count as well
    (`health_vendored.vendored_targets`).

    Raises on a render failure rather than returning None. Fail closed: a role whose templates
    stopped rendering must not degrade to the guess-the-name path, where a miss reads as a skip.
    """
    # `rendered_docs` checks the role directory first, so a block tag costs a stat, and a broken
    # renderer environment cannot fail a tag that was never a role.
    docs = rendered_docs(role, roles_dir)
    if docs is None:
        return None
    targets = set()
    for doc in docs:
        if doc.get("kind") in kinds:
            meta = doc.get("metadata") or {}
            targets.add(
                (
                    meta.get("namespace") or default_namespace,
                    doc["kind"],
                    meta.get("name", ""),
                )
            )
    targets |= vendored_targets(roles_dir / role, default_namespace, kinds)
    return sorted(targets)


def role_workload_targets(
    role: str, default_namespace: str, roles_dir: Path = K8S_ROLES
) -> list[tuple[str, str, str]] | None:
    """[(namespace, kind, name)] every workload `role`'s rendered manifests declare.

    None when `role` is not a k8s role this can resolve — then the caller falls back to
    probing the tag name itself, which is what lets `--docker` pick up a Pi service.

    A deploy tag is a role name, NOT a workload name, and for four roles today it names no
    workload at all: observability deploys grafana/loki/prometheus/tempo/otel-collector/
    kube-state-metrics, scrutiny deploys scrutiny-{web,influxdb,collector}, cloudflare-ddns
    deploys cloudflare-ddns-{direct,proxied}, and dri-device-plugin's DaemonSet lives in
    kube-system rather than the default namespace. All four made `probe.py health <tag>` report
    "no Deployment or DaemonSet", which the deploy notifier skipped — so the gate silently did
    not run. Seven more roles (crowdsec, freshrss, karakeep, loki-homelab, n8n, pihole,
    prowlarr) deploy a workload named after the tag PLUS siblings that went unchecked.

    Raises when a role with vendored files resolves no workload, which run_health reports as
    a failure (`health_vendored.require_a_vendored_workload`).
    """
    targets = _role_kind_targets(role, default_namespace, WORKLOAD_KINDS, roles_dir)
    if targets is not None:
        require_a_vendored_workload(roles_dir / role, targets)
    return targets


def role_scalable_targets(
    role: str, default_namespace: str, roles_dir: Path = K8S_ROLES
) -> list[tuple[str, str, str]] | None:
    """[(namespace, kind, name)] for every Deployment and StatefulSet `role` renders.

    The workloads `kubectl scale` reaches, which is what `probe.py shed-set` lists. A
    DaemonSet runs one pod per node and has no replica count to lower. None on the same terms
    as role_workload_targets.
    """
    return _role_kind_targets(
        role, default_namespace, {"Deployment", "StatefulSet"}, roles_dir
    )


def role_cronjob_targets(
    role: str, default_namespace: str, roles_dir: Path = K8S_ROLES
) -> list[tuple[str, str]] | None:
    """[(namespace, name)] for every CronJob `role`'s rendered manifests declare.

    Consulted by run_health only as a fallback, when role_workload_targets found nothing —
    a role that deploys both a Deployment and a CronJob is gated on the Deployment,
    not on this. Only two roles are CronJob-only
    (configarr, pi-peer-backup), both gated by a Job in `<tag>-verify` at each revision;
    this is the read-only, after-the-fact check for the same claim `probe.py health` already
    makes for a Deployment. Two censuses pin that pair from opposite sides, and both assert
    equality rather than a lower bound so a third role cannot join unnoticed:
    scripts/diagnostics/tests/probe_health/test_probe_health_resolver.py from the health-gate side, and
    tests/deploy/test_cronjob_only_roles_include_the_gate.py from the deploy side.
    """
    targets = _role_kind_targets(role, default_namespace, {"CronJob"}, roles_dir)
    if targets is None:
        return None
    return [(namespace, name) for namespace, _kind, name in targets]


def format_role_health(
    role: str,
    checked: Sequence[tuple[str, str, str, Workload | None, list[Pod]]],
    now: datetime,
) -> tuple[str, int]:
    """(text, exit code) for a role whose manifests declare at least one workload.

    `checked` is [(namespace, kind, name, workload or None, its pods)]. A None workload is the safety-critical case this function exists for: the role's manifests
    declare that object and the cluster does not have it, which is a failed deploy, so it exits
    1 and never `PROBE_NOT_APPLICABLE`, the code the notifier reads as a skip.

    Only the first line reaches the Discord verdict (the notifier reads `splitlines()[0]`), so
    it carries the whole result. A line per failed workload follows it; a healthy one gets none.
    """
    missing, unhealthy, lines = [], [], []
    for namespace, kind, name, workload, pods in checked:
        if workload is None:
            missing.append(f"{kind} {namespace}/{name}")
            lines.append(
                f"  {namespace}/{name}: MISSING — the role's manifests declare this {kind} "
                "and the cluster does not have it (deploy failed?)"
            )
            continue
        text, code = format_k8s_health(workload, pods, f"{namespace}/{name}", now)
        if code:
            lines.append(f"  {text}")
            unhealthy.append(f"{namespace}/{name}")

    failed = missing + unhealthy
    if failed:
        head = (
            f"{role}: {len(failed)} of {len(checked)} workloads FAILED the gate — "
            + ", ".join(failed)
        )
        return "\n".join([head, *lines]), 1
    noun = "workload" if len(checked) == 1 else "workloads"
    head = f"{role}: all {len(checked)} {noun} healthy"
    return "\n".join([head, *lines]), 0


def _read(
    cluster: str, args: Sequence[str], tools: Tools = DEFAULT_TOOLS
) -> JsonObject | None:
    """`kubectl <args>` parsed as a JSON object, or None when the object does not exist.

    Only kubectl's own `(NotFound)` answer means absent. Any other failure (a timeout, an
    apiserver that did not answer, a Forbidden, output that is not JSON) means the probe did
    not see the cluster, and reading it as None printed MISSING for a workload nobody looked
    at, or the no-Deployment line `detach_notify` counts as a skip.

    Raises:
        observability.Unreadable: the read failed for any reason but NotFound.
    """
    what = f"kubectl {' '.join(args)}"
    try:
        proc = kubectl(cluster, *args, tools=tools)
    except subprocess.TimeoutExpired as exc:
        raise observability.Unreadable(
            f"{what} timed out after {exc.timeout}s"
        ) from None
    if proc.returncode != 0:
        if "(NotFound)" in proc.stderr:
            return None
        raise observability.Unreadable(f"{what} failed: {proc.stderr.strip()[:300]}")
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict):
        raise observability.Unreadable(
            f"{what} returned output that is not a JSON object"
        )
    return doc


def _fetch_workload(
    name: str, namespace: str, cluster: str, tools: Tools = DEFAULT_TOOLS
) -> tuple[Workload | None, list[Pod]]:
    """(workload or None, its pods) for one name, tried across WORKLOAD_KINDS.

    Asking for the wrong kind answers NotFound, so the fallback costs one extra call only
    for the DaemonSets and for a name that matches nothing. Any other failed read raises
    `observability.Unreadable` through `_read`.
    """
    for kind in WORKLOAD_KINDS.values():
        doc = _read(cluster, k8s_deploy_args(name, namespace, kind=kind), tools)
        if doc:
            workload = Workload.from_item(doc)
            pods = _read(
                cluster, k8s_pods_args(name, namespace, workload.pod_selector), tools
            )
            return workload, parse_pods(pods)
    return None, []


def _with_alert_plane(
    role: str,
    text: str,
    code: int,
    ready_at: float | None,
    prom: health_alerts.PromTools,
    read: health_plumbing.Reader,
) -> tuple[str, int]:
    """(text, exit code) with the tag's plumbing check, then the alert plane, folded in.

    A failed rollout returns unchanged, without the alert plane's waits. A failing alert plane
    puts its own head line first, because the notifier reports only the first line.
    `read` is `_read` bound to the gate's cluster, for `health_plumbing.with_checks`.
    """
    if not code:
        text, code = health_plumbing.with_checks(role, text, read)
    if code:
        return text, code
    entry = _entries().get(role)
    plane_code, lines = health_alerts.check(role, ready_at, entry, prom)
    if plane_code:
        head = f"{role}: the alert plane FAILED the gate after a healthy rollout"
        return "\n".join([head, *lines, text]), 1
    return "\n".join([text, *lines]), 0


def _fetch_cronjob(
    role: str, name: str, namespace: str, cluster: str, tools: Tools = DEFAULT_TOOLS
) -> tuple[
    JsonObject | None,
    Mapping | None,
    JsonObject | None,
    health_cronjob.FluxRevision,
]:
    """(CronJob or None, its latest owned Job or None, that Job's pods or None, reference).

    The reference is `role`'s `health_cronjob.FluxRevision`.
    """
    cronjob = _read(cluster, k8s_cronjob_args(name, namespace), tools)
    jobs = _read(cluster, k8s_jobs_args(namespace), tools)
    latest_job = latest_owned_job(jobs, name)
    pods = None
    if latest_job:
        job_name = (latest_job.get("metadata") or {}).get("name", "")
        pods = _read(cluster, k8s_job_pods_args(job_name, namespace), tools)
    kustomization = _read(cluster, k8s_kustomization_args(role), tools)
    revision = health_cronjob.flux_revision(kustomization, jobs, name)
    return cronjob, latest_job, pods, revision


def format_role_cronjob_health(
    role: str,
    checked: Sequence[
        tuple[
            str,
            str,
            Mapping | None,
            Mapping | None,
            Mapping | None,
            health_cronjob.FluxRevision,
        ]
    ],
    now: datetime,
    suspended: Container[str] = frozenset(),
    schedule_gated: Container[str] = frozenset(),
) -> tuple[str, int]:
    """(text, exit code) for a role whose manifests declare at least one CronJob.

    `checked` is [(namespace, name, cronjob doc or None, latest Job or None, pods doc or
    None, reference)], as `_fetch_cronjob` reads it. Mirrors format_role_health's shape and
    its rule for an absence: a CronJob the manifests declare and the cluster lacks exits 1 here
    too, via format_cronjob_health's "no CronJob" message.

    `suspended` is the `namespace/name` set whose manifest declares `suspend: true`
    (`health_cronjob.declared_suspended`). A live-suspended CronJob in it passes with no Job
    to read, and one outside it fails as drift (`health_cronjob.format_suspended`).

    `schedule_gated` is the `namespace/name` set whose manifest carries
    `health_cronjob.SCHEDULE_GATE`: no gate Job runs it, so its schedule is the gate
    (`health_cronjob.format_schedule_gated`).
    """
    unhealthy, lines = [], []
    for namespace, name, cronjob, latest_job, pods, deploy_applied_at in checked:
        full = f"{namespace}/{name}"
        gate = (
            format_schedule_gated if full in schedule_gated else format_cronjob_health
        )
        text, code = format_suspended(full, cronjob, suspended) or gate(
            full, cronjob, latest_job, pods, deploy_applied_at, now
        )
        lines.append(f"  {text}")
        if code:
            unhealthy.append(f"{namespace}/{name}")

    if unhealthy:
        head = (
            f"{role}: {len(unhealthy)} of {len(checked)} CronJobs FAILED the gate — "
            + ", ".join(unhealthy)
        )
        return "\n".join([head, *lines]), 1
    noun = "CronJob" if len(checked) == 1 else "CronJobs"
    head = f"{role}: all {len(checked)} {noun} healthy"
    return "\n".join([head, *lines]), 0


# None is a meaningful `served=` value (the node read failed), so it cannot mean 'not supplied'.
class _Unset(enum.Enum):
    UNSET = enum.auto()


_UNSET = _Unset.UNSET


def run_health(
    container: str,
    docker: bool = False,
    cluster: str = DEFAULT_CLUSTER,
    served: str | None | _Unset = _UNSET,
    tools: Tools = DEFAULT_TOOLS,
    roles_dir: Path = K8S_ROLES,
    prom: health_alerts.PromTools = health_alerts.DEFAULT_PROM,
    on_origin: Callable[..., bool] = health_checkout.role_on_origin,
    stale_reason: Callable[
        [str, Path, Callable[..., bool]], str | None
    ] = health_checkout.stale_checkout_reason,
) -> int:
    """k8s workload health by default, the Pi's Docker container with --docker.

    k8s first because that is where ~50 of the ~55 services live. `tools` is the kubectl
    boundary of the k8s reads, injectable so a test can fail them without patching.
    `roles_dir` is where the k8s roles live, injectable so a test can resolve a fixture role;
    `stale_reason` is the stale-checkout refusal (`health_checkout`) and `on_origin` its git read.
    `prom` is the alert plane's Prometheus boundary, read for a role-resolved tag only: the
    Pi's `--docker` path and a guessed workload name stay on the rollout verdict alone.
    """
    if docker:
        # Only docker's own "no such object" means absent. A failed ssh or an unparseable
        # inspect is a read that did not happen, never MISSING.
        argv = ssh_argv(PI_HOST, shlex.join(inspect_argv(container)))
        out = subprocess.run(argv, capture_output=True, text=True)
        absent = out.returncode != 0 and "no such object" in out.stderr.lower()
        if out.returncode != 0 and not absent:
            print(
                f"ssh {PI_HOST} docker inspect {container} failed: {out.stderr.strip()}",
                file=_sys.stderr,
            )
            return PROBE_UNREADABLE
        try:
            data = [] if absent else json.loads(out.stdout)
        except json.JSONDecodeError:
            print(
                f"ssh {PI_HOST} docker inspect {container} returned unparseable output",
                file=_sys.stderr,
            )
            return PROBE_UNREADABLE
        text, code = format_health(data, container, declared=declared_on_pi(container))
        print(text)
        return code

    # Check first, so a wrong-cluster refusal is one line naming the container, not an exception
    # from the first fetch.
    served_name = served_cluster() if isinstance(served, _Unset) else served
    refusal = cluster_refusal(cluster, served_name)
    if refusal:
        # No workload was looked at: a read that did not happen, not a verdict.
        print(f"{container}: {refusal}", file=_sys.stderr)
        return PROBE_UNREADABLE

    # Before the resolver: an old definition of the role yields no verdict.
    if stale := stale_reason(container, roles_dir, on_origin):
        print(f"{container}: {stale}", file=_sys.stderr)
        return PROBE_UNREADABLE

    ns = core.k8s_namespace()
    read = functools.partial(_read, cluster, tools=tools)
    try:
        targets = role_workload_targets(container, ns, roles_dir)
    except Exception as exc:
        print(
            f"{container}: could not resolve which workloads this role deploys ({exc}) — "
            "reporting a failure rather than a gate that did not run"
        )
        return 1

    if targets is None:
        # A miss here means the tag is not a k8s workload name, which lets --docker take over.
        workload, pods = _fetch_workload(container, ns, cluster, tools)
        text, code = format_k8s_health(
            workload, pods, container, datetime.now(timezone.utc)
        )
        print(text)
        return PROBE_NOT_APPLICABLE if workload is None else code

    if not targets and container == health_backup_targets.BACKUP_ROLE:
        return health_backup_targets.report(read, prom, _with_alert_plane)

    if not targets:
        # CronJob-only path; a role deploying both is gated on its rollout above, not here.
        try:
            cronjob_targets = role_cronjob_targets(container, ns, roles_dir)
        except Exception as exc:
            print(
                f"{container}: could not resolve which CronJobs this role deploys ({exc}) — "
                "reporting a failure rather than a gate that did not run"
            )
            return 1
        if cronjob_targets:
            now = datetime.now(timezone.utc)
            checked = [
                (
                    namespace,
                    name,
                    *_fetch_cronjob(container, name, namespace, cluster, tools),
                )
                for namespace, name in cronjob_targets
            ]
            docs = rendered_docs(container, roles_dir) or []
            text, code = format_role_cronjob_health(
                container,
                checked,
                now,
                declared_suspended(docs, ns),
                declared_schedule_gated(docs, ns),
            )
            text, code = _with_alert_plane(container, text, code, None, prom, read)
            print(text)
            return code
        # Genuinely nothing to gate — a Job-only role (media-volume, netpol-baseline) whose
        # one-shot setup Jobs are already gated to completion at deploy time inline, or a role
        # with neither.
        # DECIDED: PROBE_NOT_APPLICABLE, a skip (#7895), not exit 1, which made `probe.py health
        # <role>` unpassable on a healthy deploy. Exit 0 hid the skip from the notifier,
        # which matched this message's wording instead. Gating the probe Jobs instead was
        # rejected: their `ttlSecondsAfterFinished: 86400` deletes them a day after a deploy, so
        # a later run would fail a healthy cluster.
        text, code = _with_alert_plane(
            container,
            f"{container}: the role declares no rollout-checkable workload "
            "(no Deployment, DaemonSet or StatefulSet in its manifests) — nothing to gate",
            0,
            None,
            prom,
            read,
        )
        print(text)
        return code or PROBE_NOT_APPLICABLE

    now = datetime.now(timezone.utc)
    checked = [
        (namespace, kind, name, *_fetch_workload(name, namespace, cluster, tools))
        for namespace, kind, name in targets
    ]
    text, code = format_role_health(container, checked, now)
    ready_at = health_alerts.pods_ready_at(pod for c in checked for pod in c[4])
    text, code = _with_alert_plane(container, text, code, ready_at, prom, read)
    print(text)
    return code


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("container", help="service name, e.g. jellyfin")
    flag(
        parser,
        "--docker",
        "inspect the Pi's Docker container instead of a k8s Deployment",
    )
    parser.add_argument(
        "--cluster",
        choices=sorted(CLUSTER_NODES),
        # SUPPRESS, not DEFAULT_CLUSTER: a subparser default overwrites the root's value, so
        # `--cluster stage` would read prod.
        default=argparse.SUPPRESS,
        help="which cluster the verdict is about (default: prod). The gate refuses rather "
        "than answering when the local kubectl serves a different one (#1663). Ignored "
        "with --docker, which reaches the Pi over ssh.",
    )


HEALTH = Subcommand(
    name="health",
    summary="k8s rollout + recent-restart rollup (exit 0 = healthy)",
    help="k8s rollout + restart rollup; exit 3 when the tag names nothing to check",
    arguments=_arguments,
    run=run_health,
    exits=("healthy", "unhealthy or missing"),
)
