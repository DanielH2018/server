"""Rendered-manifest property rows about a container's declared ports.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

import re

from _k8s_render import pod_spec
from _property_table import Property
from _workload_property_rows import OBSERVABILITY, POD_KINDS

# Kubernetes IANA_SVC_NAME: at most 15 characters, lowercase alphanumerics and '-'.
_PORT_NAME_MAX = 15
_PORT_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
_LETTER = re.compile(r"[a-z]")


def _named_ports(role: str, tpl: str, doc: dict):
    """One subject per named container port, init containers included."""
    if doc.get("kind") not in POD_KINDS:
        return
    pod = pod_spec(doc)
    for container in (pod.get("initContainers") or []) + (pod.get("containers") or []):
        for port in container.get("ports") or []:
            if "name" in port:
                key = f"{doc['metadata']['name']}:{container['name']}:{port['name']}"
                yield key, port


def _port_name_offence(role: str, port: dict) -> str | None:
    name = str(port["name"])
    if len(name) > _PORT_NAME_MAX:
        return f"port name {name!r} is {len(name)} characters; Kubernetes allows {_PORT_NAME_MAX}"
    if not _PORT_NAME.fullmatch(name):
        return (
            f"port name {name!r} is not lowercase alphanumerics and '-', "
            "starting and ending with an alphanumeric"
        )
    if "--" in name:
        return f"port name {name!r} holds consecutive hyphens"
    if not _LETTER.search(name):
        return f"port name {name!r} holds no letter, so Kubernetes reads it as a number"
    return None


def _observability_host_ports(role: str, tpl: str, doc: dict):
    if role != OBSERVABILITY or doc.get("kind") not in POD_KINDS:
        return
    pod = pod_spec(doc)
    for container in (pod.get("initContainers") or []) + (pod.get("containers") or []):
        for port in container.get("ports") or []:
            if "hostPort" in port:
                yield f"{doc['metadata']['name']}:{port['hostPort']}", port


def _host_ip_offence(role: str, port: dict) -> str | None:
    if port.get("hostIP") == "127.0.0.1":
        return None
    return (
        f"hostPort {port['hostPort']} has hostIP {port.get('hostIP')!r}, not 127.0.0.1"
    )


def _services(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Service":
        yield doc["metadata"]["name"], doc["spec"]


def _external_ips_offence(role: str, spec: dict) -> str | None:
    if role == "traefik" or not spec.get("externalIPs"):
        return None
    return "spec.externalIPs is set; Kubernetes is removing it, so use a hostPort with a hostIP"


def _load_balancers(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Service" and doc["spec"].get("type") == "LoadBalancer":
        yield doc["metadata"]["name"], doc["spec"]


def _node_port_allocation_offence(role: str, spec: dict) -> str | None:
    if spec.get("allocateLoadBalancerNodePorts") is False:
        return None
    return (
        "allocateLoadBalancerNodePorts is not false, so Kubernetes allocates node ports"
    )


PORT_PROPERTIES = (
    Property(
        name="observability-host-ports-are-on-127-0-0-1",
        reason=(
            "Programs on the host dial the collector, Loki, Prometheus and Tempo at "
            "127.0.0.1 through these hostPorts, so each names that address. The address is "
            "written here, not read from the role's variables, so changing a variable cannot "
            "move the expected value with it. A port that stops rendering fails too."
        ),
        select=_observability_host_ports,
        offence=_host_ip_offence,
        red=(OBSERVABILITY, {"hostPort": 4317}),
        green=(OBSERVABILITY, {"hostPort": 4317, "hostIP": "127.0.0.1"}),
        more_red=((OBSERVABILITY, {"hostPort": 3100, "hostIP": "0.0.0.0"}),),
        min_matches=4,
        must_find=frozenset(
            {"otel-collector:4317", "loki:3100", "prometheus:9090", "tempo:3200"}
        ),
    ),
    Property(
        name="container-port-names-are-iana-svc-names",
        reason=(
            "Kubernetes validates a container port name as an IANA_SVC_NAME: at most 15 "
            "characters, matching [a-z0-9]([a-z0-9-]*[a-z0-9])? with no '--', and holding a letter. "
            "scripts/validate/render_lib/k8s.py's OpenAPI validation does not check it, so "
            "#6537's 16-character `dockerhub-mirror` passed every PR check and first failed "
            "at Flux's dry run, which held the deploy (#6543)."
        ),
        select=_named_ports,
        offence=_port_name_offence,
        red=("zot", {"name": "dockerhub-mirror", "containerPort": 5000}),
        green=("zot", {"name": "dockerhub", "containerPort": 5000}),
        more_red=(
            ("zot", {"name": "Dockerhub", "containerPort": 5000}),
            ("zot", {"name": "docker--hub", "containerPort": 5000}),
            ("zot", {"name": "8080", "containerPort": 5000}),
        ),
        more_green=(("zot", {"name": "dockerhub-mirro", "containerPort": 5000}),),
        # 56 named ports render. Close enough to notice a contraction.
        min_matches=50,
        must_find=frozenset({"zot:zot:zot", "traefik:traefik:http"}),
    ),
    Property(
        name="load-balancer-services-allocate-no-node-ports",
        reason=(
            "MetalLB and kube-proxy serve a LoadBalancer Service on its own addresses, so its "
            "node ports have no client. The field stops an allocation and releases no port a "
            "Service already holds. `probe.py vip-placement` reads the live ports."
        ),
        select=_load_balancers,
        offence=_node_port_allocation_offence,
        red=("mosquitto", {"type": "LoadBalancer"}),
        green=(
            "mosquitto",
            {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": False},
        ),
        more_red=(
            (
                "mosquitto",
                {"type": "LoadBalancer", "allocateLoadBalancerNodePorts": True},
            ),
        ),
        min_matches=4,
        must_find=frozenset({"mosquitto-lan", "pihole-dns", "traefik"}),
    ),
    Property(
        name="only-traefik-sets-external-ips",
        reason=(
            "Kubernetes deprecated Service externalIPs and plans to remove them "
            "(docs/recovery/upgrades/k3s-upgrade.md). Traefik's Service is the one left to move."
        ),
        select=_services,
        offence=_external_ips_offence,
        red=("valheim", {"externalIPs": ["10.0.0.215"]}),
        green=("traefik", {"externalIPs": ["10.0.0.215"]}),
        more_green=(("valheim", {"type": "ClusterIP"}),),
        min_matches=50,
        must_find=frozenset({"traefik"}),
    ),
)
