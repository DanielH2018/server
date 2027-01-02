"""`probe.py usage` -- how the services are used, read from Prometheus and the IngressRoutes.

Four tables:

1. Requests per service over the whole retention window, summed across the service's
   IngressRoutes. Traefik labels each route `<namespace>-<route>-<hash>@kubernetescrd`, and a
   route is named `<service>[-public|-monitoring|-push-monitoring|-read|-public-<path>]`, so
   the service is the name up to the first `ROUTE_WORDS` segment. Traefik creates a route's
   series only on its first request, so the live IngressRoutes seed every service at 0.
2. Each container's memory request, limit and 7-day p95 working set. The p95 of a
   container at a `CENSUS_PRIORITY_CLASSES` class is also recorded by `docs/reference/critical_memory.py`, and CI fails one
   whose request is under `UNDER_REQUEST` of it.
3. Each container's CPU request, limit and 7-day p95 rate, beside its worst `CPU_WINDOW`
   window of CFS throttling and of CPU and memory pressure (PSI "some": the share of wall
   time at least one of its tasks waited). `throttled` marks a throttled container in a pod
   that met the `ContainerCPUThrottled` rule's condition: both of its gates, `THROTTLED` and
   `THROTTLED_CORES`, over the pod's summed containers in one window. The table therefore
   explains that alert after the fact.
4. Each PVC's fill and its projected days to full. A `RETENTION_BOUND` claim has no day count.

A report, not a verdict: it exits 0 once every query answered, and 75 when one did not.
"""

import argparse
import re
from collections.abc import Iterable, Sequence


from diagnostics.probe_lib.cli_parser import Subcommand, flag
from lib import observability
from diagnostics.probe_lib.health_alerts import (
    Query,
    prom_query,
    sample_value,
    series_labels,
)
from diagnostics.probe_lib.metrics import SPAN_PROMQL, format_span
from lib.container_entry import SERVICE_TIERS
from lib.json_types import JsonObject
from lib.kubectl import DEFAULT_CLUSTER, kubectl_json

ROUTE_WORDS = frozenset({"public", "monitoring", "push", "read"})
KINDS = ("lan", "public", "api", "monitoring")
_CRD_HASH = re.compile(r"-[0-9a-f]{20}$")

INGRESSROUTES_ARGS = ("get", "ingressroutes.traefik.io", "-A", "-o", "json")


def requests_query(window_s: float) -> str:
    """Each Traefik service's request count over the last `window_s` seconds."""
    return (
        f"sum by (service) (increase(traefik_service_requests_total[{int(window_s)}s]))"
    )


MEMORY_WINDOW = "7d"
P95_QUERY = (
    "max by (namespace, pod, container) (quantile_over_time(0.95, "
    'container_memory_working_set_bytes{container!="",container!="POD"}'
    f"[{MEMORY_WINDOW}]))"
)
REQUEST_QUERY = (
    "max by (namespace, pod, container) "
    '(kube_pod_container_resource_requests{resource="memory"}) '
    '* on (namespace, pod) group_left () (kube_pod_status_phase{phase="Running"} == 1)'
)
LIMIT_QUERY = REQUEST_QUERY.replace("requests", "limits")
CPU_REQUEST_QUERY = REQUEST_QUERY.replace('"memory"', '"cpu"')
CPU_LIMIT_QUERY = LIMIT_QUERY.replace('"memory"', '"cpu"')
NEAR_LIMIT = 0.80
REQUEST_SLACK = 0.25
UNDER_REQUEST = 0.5

# Prometheus's time and size retention stop this claim's growth, so a straight line through the last
# 7 days names a full date that never comes.
RETENTION_BOUND = frozenset({("observability", "prometheus-data")})
CENSUS_PRIORITY_CLASSES = frozenset(SERVICE_TIERS.values())
# A pod that ran in the window but is gone keeps its p95 series, so the join reads pod_info over the
# window.
CRITICAL_P95_QUERY = (
    f"{P95_QUERY} and on (namespace, pod) max by (namespace, pod) (max_over_time("
    f'kube_pod_info{{priority_class=~"{"|".join(sorted(CENSUS_PRIORITY_CLASSES))}"}}'
    f"[{MEMORY_WINDOW}]))"
)

_CONTAINER = '{container!="",container!="POD"}'
CPU_P95_QUERY = (
    "max by (namespace, pod, container) (quantile_over_time(0.95, "
    f"rate(container_cpu_usage_seconds_total{_CONTAINER}[5m])[{MEMORY_WINDOW}:5m]))"
)
CPU_WINDOW = "15m"
THROTTLED = 0.25
THROTTLED_CORES = 0.05
STALLED = 0.10


def _worst_window(rate_expr: str, by: str = "namespace, pod, container") -> str:
    return f"max by ({by}) (max_over_time(({rate_expr})[{MEMORY_WINDOW}:5m]))"


def _pod_rate(family: str) -> str:
    return (
        f"sum by (namespace, pod) (rate(container_cpu_cfs_{family}{_CONTAINER}"
        f"[{CPU_WINDOW}]))"
    )


# A container with no CPU limit has 0/0 periods, a NaN that `>= 0` drops.
THROTTLE_QUERY = _worst_window(
    f"rate(container_cpu_cfs_throttled_periods_total{_CONTAINER}[{CPU_WINDOW}]) / "
    f"rate(container_cpu_cfs_periods_total{_CONTAINER}[{CPU_WINDOW}]) >= 0"
)
# ContainerCPUThrottled's condition: both gates over the pod's summed containers.
THROTTLED_POD_QUERY = _worst_window(
    f"{_pod_rate('throttled_periods_total')} / {_pod_rate('periods_total')} > {THROTTLED} "
    f"and {_pod_rate('throttled_seconds_total')} > {THROTTLED_CORES}",
    by="namespace, pod",
)
CPU_PSI_QUERY = _worst_window(
    f"rate(container_pressure_cpu_waiting_seconds_total{_CONTAINER}[{CPU_WINDOW}])"
)
MEMORY_PSI_QUERY = CPU_PSI_QUERY.replace("_cpu_", "_memory_")

_PVC = "max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_{}_bytes)"
USED_QUERY = _PVC.format("used")
CAPACITY_QUERY = _PVC.format("capacity")
GROWTH_QUERY = f"deriv({USED_QUERY}[7d:1h])"
PVC_FULL = 0.80
PVC_HORIZON_DAYS = 90

# Kubernetes' generated-name alphabet has no vowels and no 0, 1 or 3.
_GEN = "[bcdfghjklmnpqrstvwxz2456789]"
_WORKLOAD_SUFFIXES = (
    re.compile(rf"-{_GEN}{{6,10}}-{_GEN}{{5}}$"),  # Deployment pod
    re.compile(rf"-\d{{8,}}-{_GEN}{{5}}$"),  # CronJob pod
    re.compile(rf"-{_GEN}{{5}}$"),  # DaemonSet or Job pod
    re.compile(r"-\d+$"),  # StatefulSet pod
)


def route_service(label: str, namespaces: set[str]) -> tuple[str, str] | None:
    """`(service, kind)` for a Traefik `service` label, or None for Traefik's own. Pure."""
    name, _, provider = label.partition("@")
    if provider == "internal":
        return None
    if provider == "kubernetescrd":
        name = _CRD_HASH.sub("", name)
        for ns in sorted(namespaces, key=len, reverse=True):
            if name.startswith(ns + "-"):
                name = name[len(ns) + 1 :]
                break
    return route_kind(name)


def route_kind(name: str) -> tuple[str, str]:
    """`(service, kind)` for an IngressRoute name. Pure.

    `kind` is one of `KINDS`: `monitoring` for a route with a `monitoring` segment, `public`
    for `<service>-public`, `lan` for the bare `<service>`, and `api` for any other suffix,
    such as `-public-api-trpc` or `-read`.
    """
    parts = name.split("-")
    cut = next((i for i, p in enumerate(parts) if i and p in ROUTE_WORDS), len(parts))
    rest = parts[cut:]
    if "monitoring" in rest:
        kind = "monitoring"
    elif rest == ["public"]:
        kind = "public"
    elif not rest:
        kind = "lan"
    else:
        kind = "api"
    return "-".join(parts[:cut]), kind


def format_requests(
    series: Iterable[JsonObject],
    routes: Sequence[tuple[str, str]],
    window_s: float,
) -> list[str]:
    """The requests table, one row per service, busiest first. Pure.

    `routes` is the live IngressRoutes as `(namespace, name)` pairs. Each one seeds its
    service at 0, so a service no client has requested still gets a row. `total` sums the
    LAN, public and API routes; the monitoring routes carry probe traffic, so they sit in
    their own column and stay out of the total.
    """
    namespaces = {namespace for namespace, _ in routes}
    counts: dict[str, dict[str, float]] = {
        route_kind(name)[0]: dict.fromkeys(KINDS, 0.0) for _, name in routes
    }
    for s in series:
        parsed = route_service(series_labels(s).get("service", ""), namespaces)
        if parsed is None:
            continue
        service, kind = parsed
        row = counts.setdefault(service, dict.fromkeys(KINDS, 0.0))
        row[kind] += sample_value(s)
    width = max([len("service"), *map(len, counts)]) + 2
    unused = sum(1 for row in counts.values() if not any(row.values()))
    lines = [
        f"Requests: {len(counts)} services, {unused} with no request, over the last "
        f"{format_span(window_s)}, the whole Prometheus retention window; `total` "
        "excludes the monitoring routes",
        f"  {'service':<{width}}{'total':>10}{'lan':>10}{'public':>10}{'api':>10}"
        f"{'monitoring':>12}",
    ]
    rows = sorted(
        counts.items(),
        key=lambda kv: (-(kv[1]["lan"] + kv[1]["public"] + kv[1]["api"]), kv[0]),
    )
    for service, row in rows:
        total = row["lan"] + row["public"] + row["api"]
        cells = "".join(f"{round(row[k]):>10}" for k in KINDS[:3])
        lines.append(
            f"  {service:<{width}}{round(total):>10}{cells}{round(row['monitoring']):>12}"
        )
    return lines


def workload(pod: str) -> str:
    """The workload a pod name belongs to, its generated suffix removed. Pure."""
    for suffix in _WORKLOAD_SUFFIXES:
        stripped = suffix.sub("", pod)
        if stripped != pod:
            return stripped
    return pod


def by_container(series: Iterable[JsonObject]) -> dict[tuple[str, str, str], float]:
    """`{(namespace, workload, container): max value}` over every pod of the workload."""
    out: dict[tuple[str, str, str], float] = {}
    for s in series:
        m = series_labels(s)
        key = (
            m.get("namespace", "?"),
            workload(m.get("pod", "?")),
            m.get("container", "?"),
        )
        out[key] = max(out.get(key, 0.0), sample_value(s))
    return out


def _mib(value: float | None) -> str:
    return "-" if value is None else f"{value / 2**20:.0f}Mi"


def memory_flags(
    request: float | None, limit: float | None, p95: float | None
) -> list[str]:
    """The flags a container's row carries: `near limit` and `request off`. Pure."""
    flags: list[str] = []
    if p95 is None:
        return flags
    if limit and p95 > NEAR_LIMIT * limit:
        flags.append("near limit")
    if request and abs(p95 - request) > REQUEST_SLACK * request:
        flags.append("request off")
    return flags


def under_requested(request: float, p95: float | None) -> bool:
    """Whether a memory `request` is under `UNDER_REQUEST` of its `p95`. Pure.

    The census in `tests/k8s/rendered_properties/_memory_property_rows.py` fails a container at a
    `CENSUS_PRIORITY_CLASSES` class on it.
    """
    return p95 is not None and request < UNDER_REQUEST * p95


def format_memory(
    p95_series: Iterable[JsonObject],
    request_series: Iterable[JsonObject],
    limit_series: Iterable[JsonObject],
    show_all: bool = False,
) -> list[str]:
    """The memory table: a count line, then the flagged containers. Pure.

    A row is a container a Running pod declares a request or a limit for. Its p95 is the
    highest p95 of any pod of the same workload in the window, so a rollout does not reset it.
    `show_all` lists the unflagged rows too.
    """
    p95s = by_container(p95_series)
    requests = by_container(request_series)
    limits = by_container(limit_series)
    rows = []
    for key in set(requests) | set(limits):
        req, lim, p95 = requests.get(key), limits.get(key), p95s.get(key)
        rows.append((memory_flags(req, lim, p95), key, req, lim, p95))
    rows.sort(key=lambda r: ("near limit" not in r[0], not r[0], r[1]))
    width = max(
        [len("namespace/workload/container"), *(len("/".join(r[1])) for r in rows)]
    )
    width += 2
    flagged = sum(1 for r in rows if r[0])
    hint = "" if show_all else "; --all to list every container"
    lines = [
        f"Memory: {len(rows)} containers, {flagged} flagged against their {MEMORY_WINDOW} "
        f"p95 working set (near limit = p95 above {NEAR_LIMIT:.0%} of the limit, request "
        f"off = p95 more than {REQUEST_SLACK:.0%} from the request){hint}",
        f"  {'namespace/workload/container':<{width}}{'request':>9}{'limit':>9}{'p95':>9}  flags",
    ]
    for flags, key, req, lim, p95 in rows:
        if flags or show_all:
            row = f"  {'/'.join(key):<{width}}{_mib(req):>9}{_mib(lim):>9}{_mib(p95):>9}  "
            lines.append((row + ", ".join(flags)).rstrip())
    return lines


def _cores(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _share(value: float | None) -> str:
    return "-" if value is None else f"{value:.1%}"


def cpu_flags(
    limit: float | None,
    p95: float | None,
    throttle: float | None,
    pod_throttled: bool,
    cpu_psi: float | None,
    memory_psi: float | None,
) -> list[str]:
    """The flags a container's CPU row carries: `near limit`, `throttled`, `stalled`. Pure.

    `throttled` needs both the pod's alert condition (`pod_throttled`) and some throttling of
    this container, so an unthrottled sibling in the same pod is not marked.
    """
    flags: list[str] = []
    if limit and p95 is not None and p95 > NEAR_LIMIT * limit:
        flags.append("near limit")
    if pod_throttled and throttle:
        flags.append("throttled")
    if any(psi is not None and psi > STALLED for psi in (cpu_psi, memory_psi)):
        flags.append("stalled")
    return flags


def format_cpu(
    p95_series: Iterable[JsonObject],
    request_series: Iterable[JsonObject],
    limit_series: Iterable[JsonObject],
    throttle_series: Iterable[JsonObject],
    throttled_pod_series: Iterable[JsonObject],
    cpu_psi_series: Iterable[JsonObject],
    memory_psi_series: Iterable[JsonObject],
    show_all: bool = False,
) -> list[str]:
    """The CPU table: a count line, then the flagged containers, throttled and stalled first.

    Rows are keyed like the memory table's. The throttle and PSI columns are each the worst
    `CPU_WINDOW` window in `MEMORY_WINDOW`, so `throttled` and `stalled` on one row need not
    come from the same window. `throttled_pod_series` holds the pods whose summed containers
    met both alert gates in a window; a throttle cell of `-` is a container with no CPU limit.
    Pure.
    """
    throttled_pods = {
        (m.get("namespace", "?"), workload(m.get("pod", "?")))
        for m in map(series_labels, throttled_pod_series)
    }
    columns = [
        by_container(s)
        for s in (
            request_series,
            limit_series,
            p95_series,
            throttle_series,
            cpu_psi_series,
            memory_psi_series,
        )
    ]
    rows = []
    for key in set(columns[0]) | set(columns[1]):
        req, lim, p95, throttle, cpu_psi, memory_psi = (c.get(key) for c in columns)
        pod_throttled = key[:2] in throttled_pods
        flags = cpu_flags(lim, p95, throttle, pod_throttled, cpu_psi, memory_psi)
        rows.append((flags, key, (req, lim, p95, throttle, cpu_psi, memory_psi)))
    rows.sort(key=lambda r: (not {"throttled", "stalled"} <= set(r[0]), not r[0], r[1]))
    width = max(
        [len("namespace/workload/container"), *(len("/".join(r[1])) for r in rows)]
    )
    width += 2
    flagged = sum(1 for r in rows if r[0])
    hint = "" if show_all else "; --all to list every container"
    lines = [
        f"CPU: {len(rows)} containers, {flagged} flagged against their {MEMORY_WINDOW} p95 "
        f"rate in cores and their worst {CPU_WINDOW} window (near limit = p95 above "
        f"{NEAR_LIMIT:.0%} of the limit, throttled = a throttled container in a pod over {THROTTLED:.0%} of CFS "
        f"periods throttled and over {THROTTLED_CORES} cores lost, stalled = CPU or memory PSI some over {STALLED:.0%}){hint}",
        f"  {'namespace/workload/container':<{width}}{'request':>9}{'limit':>9}{'p95':>9}"
        f"{'throttle':>10}{'cpu psi':>9}{'mem psi':>9}  flags",
    ]
    for flags, key, (req, lim, p95, throttle, cpu_psi, memory_psi) in rows:
        if flags or show_all:
            row = (
                f"  {'/'.join(key):<{width}}{_cores(req):>9}{_cores(lim):>9}"
                f"{_cores(p95):>9}{_share(throttle):>10}{_share(cpu_psi):>9}"
                f"{_share(memory_psi):>9}  "
            )
            lines.append((row + ", ".join(flags)).rstrip())
    return lines


def _by_pvc(series: Iterable[JsonObject]) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for s in series:
        m = series_labels(s)
        out[(m.get("namespace", "?"), m.get("persistentvolumeclaim", "?"))] = (
            sample_value(s)
        )
    return out


def days_to_full(
    used: float, capacity: float, growth_per_s: float | None
) -> float | None:
    """Days until `used` reaches `capacity` at `growth_per_s`, None when not growing. Pure."""
    if growth_per_s is None or growth_per_s <= 0:
        return None
    return (capacity - used) / growth_per_s / 86400


def pvc_needs_attention(fill: float, days: float | None) -> bool:
    """Whether a PVC is over `PVC_FULL` or fills inside `PVC_HORIZON_DAYS`. Pure."""
    return fill > PVC_FULL or (days is not None and days < PVC_HORIZON_DAYS)


def format_pvcs(
    used_series: Iterable[JsonObject],
    capacity_series: Iterable[JsonObject],
    growth_series: Iterable[JsonObject],
    show_all: bool = False,
) -> list[str]:
    """The PVC table: a count line, then the PVCs that need attention, fullest first. Pure."""
    used, capacity, growth = (
        _by_pvc(used_series),
        _by_pvc(capacity_series),
        _by_pvc(growth_series),
    )
    rows = []
    for key in used:
        if capacity.get(key):
            days = (
                None
                if key in RETENTION_BOUND
                else days_to_full(used[key], capacity[key], growth.get(key))
            )
            rows.append((used[key] / capacity[key], key, days))
    rows.sort(key=lambda r: (-r[0], r[1]))
    width = max([len("namespace/pvc"), *(len("/".join(r[1])) for r in rows)]) + 2
    shown = [r for r in rows if show_all or pvc_needs_attention(r[0], r[2])]
    hint = "" if show_all else "; --all to list every PVC"
    lines = [
        f"PVCs: {len(rows)}, {sum(1 for r in rows if pvc_needs_attention(r[0], r[2]))} "
        f"over {PVC_FULL:.0%} full or full inside {PVC_HORIZON_DAYS} days at the 7d growth "
        f"rate{hint}",
        f"  {'namespace/pvc':<{width}}{'fill':>7}{'days to full':>14}",
    ]
    for fill, key, days in shown:
        when = "-" if days is None else f"{days:.0f}"
        lines.append(f"  {'/'.join(key):<{width}}{fill:>7.1%}{when:>14}")
    return lines


def ingressroutes() -> list[tuple[str, str]]:
    """The live IngressRoutes as `(namespace, name)` pairs.

    Raises:
        observability.Unreadable: kubectl failed or listed none.
    """
    doc: dict = kubectl_json(DEFAULT_CLUSTER, *INGRESSROUTES_ARGS) or {}
    routes = [
        (i["metadata"]["namespace"], i["metadata"]["name"])
        for i in doc.get("items") or []
    ]
    if not routes:
        raise observability.Unreadable(
            f"kubectl {' '.join(INGRESSROUTES_ARGS)} listed no routes"
        )
    return routes


def report(
    query: Query = prom_query,
    routes: Sequence[tuple[str, str]] = (),
    show_all: bool = False,
) -> list[str]:
    """The four tables as lines.

    Args:
        query: returns an instant query's result list; raises `observability.Unreadable` on a failed
            read.
        routes: the live IngressRoutes, as `ingressroutes` returns them.
        show_all: list every container and PVC, not just the flagged ones.

    Raises:
        observability.Unreadable: a query failed, or Prometheus reported no retention span.
    """
    span = query(SPAN_PROMQL)
    if not span:
        raise observability.Unreadable(
            f"Prometheus returned no series for {SPAN_PROMQL}"
        )
    window_s = sample_value(span[0])
    lines = format_requests(query(requests_query(window_s)), routes, window_s)
    lines.append("")
    lines += format_memory(
        query(P95_QUERY), query(REQUEST_QUERY), query(LIMIT_QUERY), show_all
    )
    lines.append("")
    lines += format_cpu(
        query(CPU_P95_QUERY),
        query(CPU_REQUEST_QUERY),
        query(CPU_LIMIT_QUERY),
        query(THROTTLE_QUERY),
        query(THROTTLED_POD_QUERY),
        query(CPU_PSI_QUERY),
        query(MEMORY_PSI_QUERY),
        show_all,
    )
    lines.append("")
    lines += format_pvcs(
        query(USED_QUERY), query(CAPACITY_QUERY), query(GROWTH_QUERY), show_all
    )
    return lines


def run_usage(ns: argparse.Namespace) -> int:
    """Print the usage report; 0 once every query answered."""
    routes = ingressroutes()
    print("\n".join(report(routes=routes, show_all=ns.all)))
    return 0


def _arguments(parser: argparse.ArgumentParser) -> None:
    flag(parser, "--all", "list every container and PVC, not only the flagged ones")


USAGE = Subcommand(
    name="usage",
    summary="requests per service over the retention window, memory and CPU request and "
    "limit against the 7d p95 with CPU throttling and pressure, and PVC fill with days to "
    "full",
    help="requests per service over the retention window, memory and CPU request and limit "
    "against the 7d p95 with CPU throttling and pressure, and PVC fill with days to full",
    arguments=_arguments,
    run=run_usage,
    dry_run=False,
)
