"""An app with an outbound policy reaches DNS and its listed targets, and nothing else.

`edge.egress` renders the policy. The rendered set is read, not the function's return, so a
role that stops staging its file fails here.
"""

import ipaddress

import pytest
from _k8s_render import host_context, rendered_docs

DNS = ("kube-system", "kube-dns", 53)
# The control-plane node's own address, on the API server's port.
API_SERVER = ("node", "control-plane", 6443)

# app -> the pods it dials, each as (namespace, app, pod port). None is the app's own namespace.
INTERNET = {
    "flaresolverr": set(),
    "freshrss": {(None, "freshrss-feed-cache", 80), (None, "karakeep", 3000)},
    "headlamp": {API_SERVER},
    "homepage": {
        API_SERVER,
        (None, "ical-proxy", 5000),
        (None, "karma", 8080),
        (None, "lidarr", 8686),
        (None, "qbittorrent", 8080),
        (None, "radarr", 7878),
        (None, "sonarr", 8989),
        (None, "traefik", 8443),
        ("observability", "prometheus", 9090),
    },
    "jellyfin": set(),
    "karakeep": {
        (None, "karakeep-chrome", 9222),
        (None, "karakeep-meilisearch", 7700),
    },
    "karakeep-chrome": set(),
    "littlelink": set(),
    "maintainerr": {
        (None, "jellyfin", 8096),
        (None, "radarr", 7878),
        (None, "sonarr", 8989),
    },
    "n8n-runners": {(None, "n8n", 5679)},
    "navidrome": set(),
    "prowlarr": {
        (None, "flaresolverr", 8191),
        (None, "lidarr", 8686),
        (None, "radarr", 7878),
        (None, "sonarr", 8989),
    },
    "qui": {
        (None, "prowlarr", 9696),
        (None, "qbittorrent", 8080),
        (None, "radarr", 7878),
        (None, "sonarr", 8989),
        (None, "traefik", 8443),
    },
    "tft-assistant": set(),
}
NO_INTERNET = {
    "artifacts": set(),
    "bento-pdf": set(),
    "docs": set(),
    "karma": {
        ("observability", "alertmanager", 9093),
        ("observability", "prometheus", 9090),
    },
    "livesync": set(),
    "texbrain": set(),
    "vault-mcp": {(None, "livesync", 5984), (None, "traefik", 8443)},
}
LIMITED = INTERNET | NO_INTERNET


@pytest.fixture(scope="module")
def policies():
    found = {}
    for _role, _name, doc in rendered_docs():
        if doc.get("kind") != "NetworkPolicy":
            continue
        app = (doc["spec"]["podSelector"].get("matchLabels") or {}).get("app")
        if app in LIMITED and "Egress" in doc["spec"]["policyTypes"]:
            assert app not in found, f"two outbound policies select {app}"
            found[app] = doc["spec"]["egress"]
    assert found.keys() == LIMITED.keys()
    return found


def _blocks(rules):
    return [p["ipBlock"] for r in rules for p in r["to"] if "ipBlock" in p]


def _admits(rules, address):
    ip = ipaddress.ip_address(address)
    return any(
        ip in ipaddress.ip_network(b["cidr"])
        and not any(ip in ipaddress.ip_network(e) for e in b.get("except", []))
        for b in _blocks(rules)
    )


@pytest.mark.parametrize("app", INTERNET)
def test_a_public_address_is_admitted_and_a_private_one_is_not(policies, app):
    ctx = host_context()
    assert _admits(policies[app], "1.1.1.1")
    for cidr in (ctx["lan_subnet"], ctx["k3s_pod_cidr"], ctx["k3s_service_cidr"]):
        inside = ipaddress.ip_network(cidr)[5]
        assert not _admits(policies[app], str(inside)), cidr
    assert not _admits(policies[app], "169.254.169.254")


@pytest.mark.parametrize("app", NO_INTERNET)
def test_an_app_without_the_internet_has_no_address_rule(policies, app):
    assert _blocks(policies[app]) == []


@pytest.mark.parametrize(("app", "dials"), LIMITED.items())
def test_the_named_pods_are_dns_and_the_apps_it_dials(policies, app, dials):
    named = set()
    api_server = {"cidr": f"{host_context()['k8s_node_client_ip']}/32"}
    for rule in policies[app]:
        for peer in rule["to"]:
            if peer.get("ipBlock") == api_server:
                named |= {(*API_SERVER[:2], port["port"]) for port in rule["ports"]}
            if "ipBlock" in peer:
                continue
            # A peer with no podSelector would admit a whole namespace.
            labels = peer["podSelector"]["matchLabels"]
            namespace = peer.get("namespaceSelector", {}).get("matchLabels", {})
            named |= {
                (
                    namespace.get("kubernetes.io/metadata.name"),
                    labels.get("app") or labels.get("k8s-app"),
                    port["port"],
                )
                for port in rule["ports"]
            }
    assert named == {DNS, *dials}
