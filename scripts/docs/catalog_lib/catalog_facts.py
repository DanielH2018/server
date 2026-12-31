#!/usr/bin/env python3
"""Node placement, route and auth-tier derivations for one ``containers_list`` entry.

Reachability itself comes from ``route_facts`` so this page and
``docs/reference/networking.md`` cannot disagree about the same service; what lives here is
what each cell says, including when no rule applies.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from docs.catalog_lib.catalog_model import K8S_ROLES, UNKNOWN
from lib.container_entry import gated
from lib.k8s_objects import K8sObject
from lib.k8s_yaml import find_claim_name_refs
from lib.repo_paths import has_builder
from docs.catalog_lib.route_facts import (
    NO_ROUTE,
    built_manifest_texts,
    has_page,
    has_route,
    open_paths,
    reachability,
    route_cell,
    route_label,
)
from renderer.renderer_lib.bundle import PATCHES_DIR
from renderer.renderer_lib.documents import parse_documents
from renderer.renderer_lib.prepull import (
    HOSTNAME,
    hostnames,
    preferred_nodes,
    required_nodes,
)
from renderer.renderer_lib.pod_names import any_pod_template
from renderer.renderer_lib.targets import vendored_paths

__all__ = [
    "NO_PODS",
    "auth_tier",
    "k8s_route",
    "local_pv_nodes",
    "node_placement",
    "pod_placement",
]


# Node placement

NO_PODS = "no pods in its render"
# Labels every node carries, so selecting on one constrains nothing.
_UNIVERSAL_LABELS = frozenset({HOSTNAME, "kubernetes.io/os", "kubernetes.io/arch"})


_PLACEMENT_KEY_RE = re.compile(r"\b(nodeSelector|affinity|nodeName)\s*:")


def _rendered_texts(role_dir: Path) -> tuple[str, ...]:
    """What a role ships to Flux: its builder's stub-mode render, then its upstream files."""
    built = built_manifest_texts(role_dir) if has_builder(role_dir) else ()
    upstream = tuple(
        path.read_text() for sub, path in vendored_paths(role_dir) if sub != PATCHES_DIR
    )
    return built + upstream


def _placement_patches(
    role_dir: Path,
) -> tuple[dict[tuple[str, str], str], list[str]]:
    """What the role's Kustomize patches do to node placement.

    Returns:
        The hostname each `(kind, name)` is pinned to by a `nodeSelector`, and the names of the
        patches that set any other placement, which no cell applies.
    """
    pins: dict[tuple[str, str], str] = {}
    unread: list[str] = []
    for sub, path in vendored_paths(role_dir):
        if sub != PATCHES_DIR or not _PLACEMENT_KEY_RE.search(path.read_text()):
            continue
        for obj, _ in parse_documents((path.read_text(),)):
            pod = (any_pod_template(obj) or {}).get("spec") or {}
            selector = pod.get("nodeSelector") or {}
            if set(selector) == {HOSTNAME} and not {"affinity", "nodeName"} & set(pod):
                pins[obj.kind, obj.name] = selector[HOSTNAME]
            else:
                unread.append(path.name)
    return pins, unread


def local_pv_nodes(role_dirs: Iterable[Path]) -> dict[str, tuple[str, ...]]:
    """The nodes each pre-bound PersistentVolume's required node affinity names, by claim.

    A pod that mounts such a claim can only schedule on those nodes, whichever role declares
    the PersistentVolume.
    """
    found: dict[str, tuple[str, ...]] = {}
    for role_dir in role_dirs:
        for obj, _ in parse_documents(_rendered_texts(role_dir)):
            if obj.kind != "PersistentVolume":
                continue
            required = (obj.spec.get("nodeAffinity") or {}).get("required") or {}
            nodes = hostnames(required.get("nodeSelectorTerms") or [])
            claim = (obj.spec.get("claimRef") or {}).get("name")
            if nodes and claim:
                found[str(claim)] = tuple(nodes)
    return found


def pod_placement(
    obj: K8sObject, pod: Mapping, pv_nodes: Mapping[str, tuple[str, ...]]
) -> str:
    """Where the pods of one workload, Job or CronJob can run, as a catalog cell.

    Args:
        obj: The document that runs the pod.
        pod: Its pod template's `spec`.
        pv_nodes: `local_pv_nodes` over every role.
    """
    selected = sorted(set(pod.get("nodeSelector") or {}) - _UNIVERSAL_LABELS)
    if selected:
        return f"{UNKNOWN} (nodeSelector on {', '.join(selected)})"
    required = required_nodes(pod)
    if required:
        return f"pinned {' or '.join(required)}"
    affinity = (pod.get("affinity") or {}).get("nodeAffinity") or {}
    if affinity.get("requiredDuringSchedulingIgnoredDuringExecution"):
        return f"{UNKNOWN} (required node affinity not on {HOSTNAME})"
    claims = [c for c in dict.fromkeys(find_claim_name_refs(pod)) if c in pv_nodes]
    if claims:
        nodes = dict.fromkeys(n for c in claims for n in pv_nodes[c])
        return f"pinned {' or '.join(nodes)} (local PV {', '.join(claims)})"
    if obj.kind == "DaemonSet":
        tolerates_all = any(
            t.get("operator") == "Exists" and not t.get("key")
            for t in pod.get("tolerations") or []
        )
        return "every node" if tolerates_all else "every untainted node"
    preferred = preferred_nodes(pod)
    if preferred:
        return f"prefers {' or '.join(preferred)}"
    return "free"


def node_placement(role_dir: Path, pv_nodes: Mapping[str, tuple[str, ...]]) -> str:
    """The node cell of a k8s role: where each pod its render and upstream files run can go.

    One placement shared by every pod is the cell. Mixed placements each name their pods, in
    render order, and a role that ships no pod reads `NO_PODS`. A patch's hostname
    `nodeSelector` is applied. A patch that sets any other placement reads `UNKNOWN`.

    Args:
        role_dir: The role's directory.
        pv_nodes: `local_pv_nodes` over every role.
    """
    pins, unread = _placement_patches(role_dir)
    if unread:
        return f"{UNKNOWN} (placement set by the patch {', '.join(unread)})"
    cells: dict[str, list[str]] = {}
    for obj, _ in parse_documents(_rendered_texts(role_dir)):
        template = any_pod_template(obj)
        if template is not None:
            pod = template.get("spec") or {}
            if node := pins.get((obj.kind, obj.name)):
                selector = {**(pod.get("nodeSelector") or {}), HOSTNAME: node}
                pod = {**pod, "nodeSelector": selector}
            cell = pod_placement(obj, pod, pv_nodes)
            cells.setdefault(cell, []).append(obj.name)
    if not cells:
        return NO_PODS
    if len(cells) == 1:
        return next(iter(cells))
    return "; ".join(f"{cell}: {', '.join(names)}" for cell, names in cells.items())


# Route


def k8s_route(
    entry: dict[str, Any],
    k8s_roles: Path = K8S_ROLES,
) -> str:
    """Derive a k8s service's route cell from what the edge routes to it, if anything.

    Args:
        entry: The service's `containers_list` entry.
        k8s_roles: Root directory of the k8s roles.

    Returns:
        A route cell string, or `NO_ROUTE` when the edge routes nothing to it.
    """
    role_dir = k8s_roles / entry["name"]
    if not has_route(role_dir, entry):
        return NO_ROUTE
    # Reachability comes from route_facts so this page and networking.md cannot disagree.
    return route_cell(
        route_label(role_dir, entry),
        reachability(role_dir, entry),
        page=has_page(role_dir, entry),
    )


# `auth_tier` is what the authelia role renders into access_control.


def auth_tier(entry: dict[str, Any], route: str) -> str:
    """The auth cell of a service whose route cell is `route`."""
    if not gated(entry):
        return "none (no route)" if route == NO_ROUTE else "no Authelia"
    policy = entry.get("auth_tier")
    tier = f"Authelia {policy}" if policy else "Authelia"
    skipped = open_paths(entry)
    return f"{tier}, not on public {', '.join(skipped)}" if skipped else tier
