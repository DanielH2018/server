"""The read doors past Authelia admit the nodes' own host processes on named paths, and no pod.

`probe.py` reads Alertmanager, Prometheus and loki-homelab, and postflight reads the *arr APIs, as
host processes. One reaches the ingress VIP as its node's cni0 gateway when the traefik pod is on
that node, and as its node's flannel.1 address when it is on the other. A door that misses one of
the four addresses answers 404, or falls through to the app's Authelia'd route, which postflight
reports as SKIP. Nothing else notices.

Run: uv run pytest tests/k8s/edge/test_host_read_doors.py
"""

import ipaddress
import re
from typing import NamedTuple

import pytest

# `scripts/diagnostics` is deliberately not on pythonpath.
from diagnostics import postflight
from _k8s_render import rendered_role_docs
from _manifest_guards import ALL_VARS_VALUES
from lib.estate import host_vars
from renderer.builders import edge


class Door(NamedTuple):
    role: str
    route: str
    asked: tuple[str, ...]
    refused: str


DOORS = [
    Door(
        "observability",
        "alertmanager-read",
        ("/api/v2/alerts", "/api/v2/silences"),
        "/api/v2/receivers",
    ),
    Door(
        "observability",
        "prometheus-monitoring",
        ("/api/v1/query", "/api/v1/query_range", "/api/v1/targets"),
        "/api/v1/admin/tsdb",
    ),
    Door(
        "loki-homelab",
        "loki-homelab-monitoring",
        ("/loki/api/v1/labels", "/loki/api/v1/query_range"),
        "/config",
    ),
    *(
        Door(app, f"{app}-monitoring", (path,), f"/api/{version}/system/status")
        for app, version in (("sonarr", "v3"), ("radarr", "v3"), ("prowlarr", "v1"))
        for path in (postflight.ARR_MONITORED_PATH[app],)
    ),
]


def _match(door: Door) -> str:
    [doc] = [
        d
        for _role, _tpl, d in rendered_role_docs(door.role)
        if d["kind"] == "IngressRoute" and d["metadata"]["name"] == door.route
    ]
    [route] = doc["spec"]["routes"]
    return route["match"]


@pytest.mark.parametrize("door", DOORS, ids=lambda door: door.route)
def test_the_door_admits_both_node_address_families_and_no_pod(door: Door):
    match = _match(door)
    wanted = (
        ALL_VARS_VALUES["k3s_cni0_gateways"] + ALL_VARS_VALUES["k3s_flannel_node_ips"]
    )
    assert len(wanted) == 4
    assert not [cidr for cidr in wanted if f"ClientIP(`{cidr}`)" not in match], match
    # DECIDED in loki-homelab's builder: this range gave every pod the whole Loki API.
    assert f"ClientIP(`{ALL_VARS_VALUES['k3s_pod_cidr']}`)" not in match


@pytest.mark.parametrize("door", DOORS, ids=lambda door: door.route)
def test_the_door_opens_the_paths_its_caller_asks_for_and_not_the_whole_api(door: Door):
    prefixes = tuple(re.findall(r"PathPrefix\(`([^`]+)`\)", _match(door)))
    assert not [path for path in door.asked if not path.startswith(prefixes)], prefixes
    assert not door.refused.startswith(prefixes), prefixes


def test_the_alertmanager_door_is_get_only_and_admits_the_lan():
    """With another method, any LAN host could POST a silence that mutes every page."""
    match = _match(DOORS[0])
    assert "Host(`alertmanager.local." in match, match
    assert "Method(`GET`)" in match, match
    assert f"ClientIP(`{ALL_VARS_VALUES['lan_subnet']}`)" in match, match
    assert match.count("PathPrefix(") == 2, match


def _admits(match: str, address: str) -> bool:
    cidrs = re.findall(r"ClientIP\(`([^`]+)`\)", match)
    assert cidrs, match
    return any(
        ipaddress.ip_address(address) in ipaddress.ip_network(cidr) for cidr in cidrs
    )


def _node_lan_addresses() -> list[str]:
    """The k3s nodes' own addresses on the house network, which no caller of these doors uses."""
    return [
        host_vars(node)["server_ip"]
        for node in ("daniel-box", "daniel-server", "daniel-pi5")
    ]


# The Alertmanager door is left out: it admits the LAN on purpose.
@pytest.mark.parametrize("door", DOORS[1:], ids=lambda door: door.route)
def test_the_door_refuses_every_node_lan_address(door: Door):
    match = _match(door)
    gateway = ALL_VARS_VALUES["k3s_cni0_gateways"][0].split("/")[0]
    assert _admits(match, gateway), match
    assert not [a for a in _node_lan_addresses() if _admits(match, a)], match


def test_the_push_door_admits_the_pi_and_no_pod_or_node():
    match = _match(Door("loki-homelab", "loki-homelab-push-monitoring", (), ""))
    assert _admits(match, host_vars("daniel-pi0")["server_ip"]), match
    pod = str(ipaddress.ip_network(ALL_VARS_VALUES["k3s_pod_cidr"])[300])
    assert not [a for a in (pod, *_node_lan_addresses()) if _admits(match, a)], match


def test_a_route_with_no_client_cidr_is_flagged():
    """The match would render `&& ()`, which Traefik rejects."""
    context = {
        "domain": "example.com",
        "k8s_namespace": "homelab",
        "k8s_tls_cert_resolver": "cloudflare",
        "container_item": {"name": "freshrss", "hostname": "freshrss", "port": 8080},
    }
    with pytest.raises(ValueError, match="at least one client CIDR"):
        edge.monitoring_route(context, "/api", [])
