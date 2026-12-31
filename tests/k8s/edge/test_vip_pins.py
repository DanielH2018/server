#!/usr/bin/env python3
"""Every workload behind a VIP or a LAN hostPort must be pinned to the node that holds the address.

MetalLB's L2Advertisement announces from
daniel-box alone (k8s/roles/metallb/builder.py documents why that is
permanent). With `externalTrafficPolicy: Local`, the announcing node forwards a packet
only to a backend on *itself* — so a VIP-backed pod scheduled onto daniel-server makes
its own service black-hole every packet.

The failure is silent in the worst way: the pod passes its probes, `kubectl get pods`
shows Running, and only traffic from the LAN disappears. A VIP-backed workload with no pin
survives only while the scheduler happens to place it correctly. A hostPort whose `hostIP` is
the node's LAN address fails the same way: on another node, nothing holds that address.

Run: uv run pytest tests/k8s/edge/test_vip_pins.py
"""

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

from _k8s_render import host_context, render_texts, rendered_docs, rendered_k8s_text

# The variable the announcement and every workload pin read.
PRIMARY_NODE_VAR = "k8s_primary_node"
# A node name no inventory holds, so a pin that reaches it can only have come from the variable.
SENTINEL_NODE = "sentinel-vip-node"

_HOSTNAME = "kubernetes.io/hostname"
_WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet"}
SPEAKER_PATCH = K8S_ROLES / "metallb" / "files" / "patches" / "speaker.yaml"

# jellyfin is pinned by storage: the media-volume `local` PV declares a required nodeAffinity.
PINNED_BY_VOLUME = {"jellyfin"}

# A matcher that stopped matching names the member it lost.
KNOWN_VIP_ROLES = frozenset({"jellyfin", "pihole", "traefik", "valheim", "wg-easy"})


def announcing_nodes() -> set[str]:
    """Every hostname the inventory render's L2Advertisements announce from."""
    docs: list[dict] = [
        as_object(d, "metallb-pool.yaml")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("metallb", "metallb-pool.yaml")
        )
        if d
    ]
    nodes = {
        selector["matchLabels"][_HOSTNAME]
        for doc in docs
        if doc.get("kind") == "L2Advertisement"
        for selector in doc["spec"].get("nodeSelectors", [])
    }
    assert nodes, (
        "no L2Advertisement nodeSelector hostname rendered — check the matcher"
    )
    return nodes


def _sentinel_overrides() -> dict:
    """The primary node variable at the sentinel, with the `hosts` entry the renderer needs."""
    box = host_context()
    node = dict(box["hosts"]["daniel-box"])
    return {
        PRIMARY_NODE_VAR: SENTINEL_NODE,
        "hosts": {**box["hosts"], SENTINEL_NODE: node},
    }


@pytest.mark.parametrize(
    ("standby_address", "interfaces"), [("192.0.2.50", ["wired0"]), ("", None)]
)
def test_the_speaker_keeps_to_the_wire_on_a_node_with_a_silent_wifi_link(
    standby_address, interfaces
):
    overrides = _sentinel_overrides()
    overrides["hosts"][SENTINEL_NODE] |= {
        "k3s_node_static_link": "wired0",
        "k3s_node_wifi_standby_address": standby_address,
    }
    [spec] = [
        as_object(doc["spec"], "L2Advertisement spec")
        for _role, tpl, doc in _docs_of(
            render_texts(overrides, only=frozenset({"metallb"}))
        )
        if tpl == "metallb-pool.yaml" and doc["kind"] == "L2Advertisement"
    ]
    assert spec.get("interfaces") == interfaces


def _lan_host_port(doc: dict) -> bool:
    """Whether a workload's container claims a hostPort on an address other than loopback."""
    if doc["kind"] not in _WORKLOAD_KINDS:
        return False
    return any(
        "hostPort" in port and port.get("hostIP") != "127.0.0.1"
        for container in doc["spec"]["template"]["spec"].get("containers", [])
        for port in container.get("ports", [])
    )


def _vip_roles(docs) -> set[str]:
    """Roles behind a LoadBalancer Service with ETP Local, or a hostPort on a LAN address."""
    docs = list(docs)
    return {role for role, _tpl, doc in docs if _lan_host_port(doc)} | {
        role
        for role, _tpl, doc in docs
        if doc["kind"] == "Service"
        and doc["spec"].get("type") == "LoadBalancer"
        and doc["spec"].get("externalTrafficPolicy") == "Local"
    }


def _pin_offences(docs, node: str) -> list[str]:
    """One line per VIP-backed workload in `docs` that is not pinned to `node`."""
    docs = list(docs)
    vip_roles = _vip_roles(docs) - PINNED_BY_VOLUME
    offences = []
    for role in sorted(vip_roles):
        workloads = [
            (tpl, doc)
            for r, tpl, doc in docs
            if r == role and doc["kind"] in _WORKLOAD_KINDS
        ]
        if not workloads:
            offences.append(f"{role} owns a VIP Service but no workload to pin")
        for tpl, doc in workloads:
            if doc["kind"] == "DaemonSet":
                continue  # already runs on every node, including the announcer
            pinned = (doc["spec"]["template"]["spec"].get("nodeSelector") or {}).get(
                _HOSTNAME
            )
            if pinned != node:
                offences.append(
                    f"{role}/{tpl} {doc['kind']}/{doc['metadata']['name']} pins "
                    f"{_HOSTNAME}={pinned!r}, not the announcing node {node!r}"
                )
    return offences


def _docs_of(texts):
    for role, tpl, text in texts:
        for doc in yaml_fast.safe_load_all(text):
            if isinstance(doc, dict) and doc.get("kind"):
                yield role, tpl, doc


def test_some_vip_services_exist():
    """Guard against the discovery logic silently matching nothing."""
    missing = KNOWN_VIP_ROLES - _vip_roles(rendered_docs())
    assert not missing, (
        f"no LoadBalancer + ETP Local Service or LAN hostPort rendered for {sorted(missing)} — check the "
        "matcher before concluding the role moved off a VIP"
    )


def test_vip_backed_workloads_are_pinned_to_the_announcing_node():
    (node,) = announcing_nodes()
    offences = _pin_offences(rendered_docs(), node)
    assert offences == [], (
        f"MetalLB announces only from {node}, so a VIP-backed pod on the other node drops "
        f"every packet while it still reports healthy: {offences}"
    )


def test_the_speaker_runs_on_the_announcing_node_alone():
    # fact: k8s/roles/metallb/CLAUDE.md#At a glance
    docs: list[dict] = [
        as_object(d, SPEAKER_PATCH.name)
        for d in yaml_fast.safe_load_all(SPEAKER_PATCH.read_text())
    ]
    [patch] = docs
    (node,) = announcing_nodes()
    assert patch["spec"]["template"]["spec"].get("nodeSelector") == {_HOSTNAME: node}


def test_an_unpinned_vip_workload_is_flagged():
    service = {
        "kind": "Service",
        "spec": {"type": "LoadBalancer", "externalTrafficPolicy": "Local"},
    }

    def deployment(pod_spec: dict) -> dict:
        return {
            "kind": "Deployment",
            "metadata": {"name": "x"},
            "spec": {"template": {"spec": pod_spec}},
        }

    unpinned = deployment({})
    pinned = deployment({"nodeSelector": {_HOSTNAME: "a"}})
    assert _pin_offences([("x", "s", service), ("x", "d", pinned)], "a") == []
    assert _pin_offences([("x", "s", service), ("x", "d", unpinned)], "a") == [
        f"x/d Deployment/x pins {_HOSTNAME}=None, not the announcing node 'a'"
    ]
    assert _pin_offences([("x", "s", service), ("x", "d", pinned)], "b") != []

    host_port = {"hostPort": 51820, "hostIP": "192.0.2.10"}
    loopback = {"hostPort": 3100, "hostIP": "127.0.0.1"}
    lan_door = deployment({"containers": [{"ports": [host_port]}]})
    assert _pin_offences([("x", "d", lan_door)], "a") != []
    loopback_door = deployment({"containers": [{"ports": [loopback]}]})
    assert _pin_offences([("x", "d", loopback_door)], "a") == []
