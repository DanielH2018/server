"""`probe.py vip-placement` — is every ETP=Local VIP backed where it is announced, with no node port?

`externalTrafficPolicy: Local` preserves the client IP (CrowdSec needs it) at the cost of a
hard placement rule: kube-proxy programs the VIP on EVERY node, and a node with no local
endpoint installs a filter-table KUBE-EXTERNAL-SERVICES DROP for it. So when the L2 announcer
and the backing pod sit on different nodes, every forwarded LAN packet dies at the announcer —
silently, with the Service Ready and the pod 1/1.

This has fired on a node join and on a cold-boot reschedule; the second took LAN DNS down. Both
times a host-originated probe read green, because kube-proxy gives node-local clients the
cluster-policy path. Nothing else in the fleet notices.

A workload deliberately parked at zero replicas has no endpoint by design, and nothing is
dropped because nothing is meant to be listening. Such a row is reported `scaled-to-zero`
and excluded from the FAIL — a check that is red whenever a service is intentionally off
trains its reader to ignore the red. The replica count is read LIVE (`kubectl get
deployments,statefulsets`) rather than from the rendered manifest: every other read here is
live, and rendering would drag in the role-name resolution `health.py` needs and this does
not.

The same rows carry each Service's allocated `nodePort` values, because the render cannot show
them: a port Kubernetes allocated stays on the Service when no manager owns the field.
"""

import argparse
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TypedDict

from diagnostics.probe_lib.cli_parser import Subcommand, flag
from lib import observability
from lib.exit_codes import PROBE_UNREADABLE
from lib.json_types import (
    JsonObject,
    JsonValue,
    as_object_list,
    object_or_empty,
    text_or,
)
from lib.kubectl import DEFAULT_CLUSTER, kubectl_argv, kubectl_json


ETP_LOCAL = "Local"


class EtpLocalService(TypedDict):
    namespace: str
    name: str
    ip: str
    selector: JsonObject
    node_ports: list[int]


def etp_local_services(services: Iterable[JsonObject]) -> list[EtpLocalService]:
    """The LoadBalancer Services whose externalTrafficPolicy is Local, as sortable rows."""
    rows: list[EtpLocalService] = []
    for svc in services:
        spec = object_or_empty(svc.get("spec"))
        if spec.get("type") != "LoadBalancer":
            continue
        if spec.get("externalTrafficPolicy") != ETP_LOCAL:
            continue
        meta = object_or_empty(svc.get("metadata"))
        status = object_or_empty(svc.get("status"))
        ingress = object_or_empty(status.get("loadBalancer")).get("ingress")
        first = (
            object_or_empty(ingress[0]) if isinstance(ingress, list) and ingress else {}
        )
        rows.append(
            {
                "namespace": text_or(meta.get("namespace")),
                "name": text_or(meta.get("name")),
                "ip": text_or(first.get("ip"), "none"),
                "selector": object_or_empty(spec.get("selector")),
                "node_ports": [
                    node_port
                    for port in as_object_list(spec.get("ports"), "ports")
                    if isinstance(node_port := port.get("nodePort"), int) and node_port
                ],
            }
        )
    return sorted(rows, key=lambda r: (r["namespace"], r["name"]))


def announcing_nodes(
    advertisements: Iterable[JsonObject], nodes: Sequence[JsonObject]
) -> set[str]:
    """Node names any L2Advertisement announces from.

    The UNION across every advertisement, deliberately: an advertisement may be scoped to
    particular `ipAddressPools`, and resolving a VIP back to its pool needs the IPAddressPool
    CRs as well. Taking the union is the permissive reading, so this probe under-reports
    rather than inventing a red on a pool it modelled wrong. The failure it exists to catch —
    one pinned announcer, the pod somewhere else — is caught exactly either way.

    An advertisement with no `nodeSelectors` announces from every node.
    """
    names = {text_or(object_or_empty(n.get("metadata")).get("name")) for n in nodes}
    announcers: set[str] = set()
    for advert in advertisements:
        selectors = object_or_empty(advert.get("spec")).get("nodeSelectors")
        if not selectors:
            return set(names)
        for selector in as_object_list(selectors, "nodeSelectors"):
            labels = object_or_empty(selector.get("matchLabels"))
            for node in nodes:
                meta = object_or_empty(node.get("metadata"))
                node_labels = object_or_empty(meta.get("labels"))
                if all(node_labels.get(k) == v for k, v in labels.items()):
                    announcers.add(text_or(meta.get("name")))
    return announcers


def ready_endpoint_nodes(slices: Iterable[JsonObject], service_name: str) -> set[str]:
    """Nodes carrying a READY endpoint for `service_name`.

    Ready is the condition that matters: an unready endpoint is not a local endpoint as far as
    kube-proxy's rule is concerned, so counting it would hide the exact outage this catches.
    """
    nodes: set[str] = set()
    for slice_ in slices:
        labels = object_or_empty(object_or_empty(slice_.get("metadata")).get("labels"))
        if labels.get("kubernetes.io/service-name") != service_name:
            continue
        for endpoint in as_object_list(slice_.get("endpoints"), "endpoints"):
            if object_or_empty(endpoint.get("conditions")).get("ready") is True:
                nodes.add(text_or(endpoint.get("nodeName")))
    return nodes - {""}


def workload_replicas(
    workloads: Iterable[JsonObject], namespace: str, selector: Mapping[str, JsonValue]
) -> list[JsonValue]:
    """Declared `spec.replicas` of every workload whose pod template matches `selector`.

    A Service's `spec.selector` must be a SUBSET of the workload's pod-template labels. An
    empty or missing selector resolves to nothing rather than to everything: `all()` over an
    empty dict is True, which would match every workload in the namespace.

    `spec.get("replicas")` is compared to 0 explicitly by the caller. A missing field means
    the API default of 1, so a falsy test would read it as zero — the fail-open hole here.
    """
    if not selector:
        return []
    counts: list[JsonValue] = []
    for workload in workloads:
        meta = object_or_empty(workload.get("metadata"))
        if meta.get("namespace") != namespace:
            continue
        spec = object_or_empty(workload.get("spec"))
        template = object_or_empty(spec.get("template"))
        labels = object_or_empty(
            object_or_empty(template.get("metadata")).get("labels")
        )
        if all(labels.get(k) == v for k, v in selector.items()):
            counts.append(spec.get("replicas"))
    return counts


def is_scaled_to_zero(
    workloads: Iterable[JsonObject], namespace: str, selector: Mapping[str, JsonValue]
) -> bool:
    """True when the Service resolves to at least one workload and EVERY one declares zero.

    Both halves matter. No workload at all stays a FAIL — a Service pointing at nothing is
    the class of bug this probe exists for, and `all()` over an empty list would pass it.
    Two workloads with one at zero and one at 1 is likewise not "off".
    """
    counts = workload_replicas(workloads, namespace, selector)
    return bool(counts) and all(count == 0 for count in counts)


def format_vip_placement(
    services: Iterable[JsonObject],
    slices: Sequence[JsonObject],
    announcers: AbstractSet[str],
    workloads: Sequence[JsonObject] = (),
) -> tuple[str, int]:
    """Render the placement verdict.

    Exit PROBE_UNREADABLE (75) INCONCLUSIVE when there is nothing to check — no ETP=Local Service, or no announcing
    node resolved. Either means the read came back empty, and an empty read must never pass:
    the same green-while-blind shape a denial-only RBAC probe has.

    A scaled-to-zero row is NOT that shape and exits 0: the read returned data and resolved a
    positive fact about the row. The OK line counts only the VIPs actually asserted, so the
    number never overstates what was checked, and names the skipped ones separately.
    """
    rows = etp_local_services(services)
    lines = []

    if not rows or not announcers:
        missing = (
            "no ETP=Local LoadBalancer Service"
            if not rows
            else "no announcing node (no L2Advertisement resolved)"
        )
        lines.append(
            f"INCONCLUSIVE: {missing} was read, so there is nothing to assert. An empty "
            "read is not a pass — check RBAC and the namespace before believing this."
        )
        return "\n".join(lines), PROBE_UNREADABLE

    stranded = []
    parked = []
    holding = []
    for row in rows:
        on = ready_endpoint_nodes(slices, row["name"])
        local = on & announcers
        if local:
            flag = "ok"
        elif is_scaled_to_zero(workloads, row["namespace"], row["selector"]):
            flag = "scaled-to-zero"
            parked.append(f"{row['namespace']}/{row['name']}")
        else:
            flag = "STRANDED"
            stranded.append(f"{row['namespace']}/{row['name']} ({row['ip']})")
        lines.append(
            f"  {row['namespace']}/{row['name']:<14} {row['ip']:<12} "
            f"endpoints={sorted(on) or '[]'} {flag}"
        )
        if node_ports := row["node_ports"]:
            ports = ", ".join(map(str, node_ports))
            holding.append(f"{row['namespace']}/{row['name']} ({ports})")

    lines.append("")
    lines.append(f"announcing nodes: {sorted(announcers)}")
    lines.append("")
    if stranded:
        lines.append(
            "FAIL: these ETP=Local VIPs have no Ready endpoint on an announcing node, so "
            "kube-proxy DROPs every forwarded packet to them at the announcer while the "
            "Service and pods read healthy: " + ", ".join(stranded)
        )
    if holding:
        lines.append(
            "FAIL: these Services hold node ports, which no client uses: "
            + ", ".join(holding)
        )
    if stranded or holding:
        return "\n".join(lines), 1
    checked = len(rows) - len(parked)
    if checked:
        summary = f"OK: all {checked} ETP=Local VIPs have a Ready endpoint on an announcing node."
    else:
        summary = (
            "OK: no ETP=Local VIP was asserted — every one declares zero replicas."
        )
    if parked:
        summary += (
            f" {len(parked)} declared zero replicas and {'was' if len(parked) == 1 else 'were'}"
            " not checked: " + ", ".join(parked)
        )
    lines.append(summary)
    return "\n".join(lines), 0


def vip_placement_args() -> list[list[str]]:
    """The five reads, in order, as kubectl arguments.

    Kept as data so `--dry-run` prints exactly what runs.
    """
    return [
        ["get", "svc", "-A", "-o", "json"],
        ["get", "endpointslices", "-A", "-o", "json"],
        ["get", "l2advertisements.metallb.io", "-A", "-o", "json"],
        ["get", "nodes", "-o", "json"],
        ["get", "deployments,statefulsets", "-A", "-o", "json"],
    ]


def run_vip_placement(
    ns: argparse.Namespace, read: Callable[..., JsonObject | None] = kubectl_json
) -> int:
    """Assert every ETP=Local VIP is backed on the node that announces it.

    `read` replaces `kubectl_json`, for a test.

    Raises:
        observability.Unreadable: one of the five reads failed.
    """
    calls = vip_placement_args()
    cluster = getattr(ns, "cluster", DEFAULT_CLUSTER)
    if getattr(ns, "dry_run", False):
        for args in calls:
            print(" ".join(kubectl_argv(*args)))
        return 0

    def items(args: list[str]) -> list[JsonObject]:
        data = read(cluster, *args)
        if data is None:
            raise observability.Unreadable(f"kubectl {' '.join(args)} failed")
        return as_object_list(data.get("items"), "kubectl items")

    services, slices, adverts, nodes, workloads = (items(args) for args in calls)
    text, code = format_vip_placement(
        services, slices, announcing_nodes(adverts, nodes), workloads
    )
    print(text)
    return code


def _arguments(parser: argparse.ArgumentParser) -> None:
    flag(parser, "--dry-run", "print the kubectl calls without making them")


VIP_PLACEMENT = Subcommand(
    name="vip-placement",
    summary="assert every ETP=Local MetalLB VIP has a Ready endpoint on its announcing node "
    "and its Service holds no node port (exit 1 when one fails)",
    help="assert every ETP=Local MetalLB VIP has a Ready endpoint on the node that "
    "announces it. A stranded VIP's announcer DROPs its traffic while the Service reads "
    "healthy, and a read that came back empty is the unreadable exit. A VIP whose "
    "workloads all declare zero replicas is reported scaled-to-zero, not stranded. A Service "
    "that holds an allocated nodePort fails too.",
    arguments=_arguments,
    run=run_vip_placement,
    exits=(
        "every VIP is backed and holds no node port",
        "a VIP is stranded, or its Service holds a node port",
    ),
)
