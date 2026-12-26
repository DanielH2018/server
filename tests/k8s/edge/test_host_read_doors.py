"""The read doors past Authelia admit the nodes' own host processes on named paths, and no pod.

`probe.py` reads Alertmanager and loki-homelab, and postflight reads the *arr APIs, as host
processes. One reaches the ingress VIP as its node's cni0 gateway when the traefik pod is on that
node, and as its node's flannel.1 address when it is on the other. A door that misses one of the
four addresses answers 404, or falls through to the app's Authelia'd route, which postflight
reports as SKIP. Nothing else notices: these routes have no other caller.

Run: uv run pytest tests/k8s/edge/test_host_read_doors.py
"""

import re
from typing import NamedTuple

import pytest

# `scripts/diagnostics` is deliberately not on pythonpath.
from diagnostics import postflight
from _k8s_render import rendered_role_docs
from _manifest_guards import ALL_VARS_VALUES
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


def test_dropping_the_bridge_grant_with_no_replacement_cidr_is_flagged():
    """The match would render `&& ()`, which Traefik rejects."""
    context = {
        "domain": "example.com",
        "k8s_namespace": "homelab",
        "k8s_bridge_client_ip": "10.0.0.161",
        "k8s_tls_cert_resolver": "",
        "container_item": {"name": "freshrss", "hostname": "freshrss", "port": 8080},
    }
    with pytest.raises(ValueError, match="at least one client CIDR"):
        edge.monitoring_route(context, "/api", include_bridge_ip=False)
