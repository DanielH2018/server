"""The edge: Authelia's database volume, the LAN-only routes, the TLS options and Traefik's API.

Each route renders with its own role's defaults, not group_vars alone: a route may read
one of them, and rendering without them raises `UndefinedError` rather than reproducing what
deploys.
"""

import ipaddress
import re
from collections.abc import Iterable

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import (
    render_role_template,
    rendered_role_docs,
    traefik_static_config,
)
from _manifest_guards import (
    ALL_VARS_VALUES,
    _k8s_entries,
    _role_context,
    _route_files,
)
from _routers import Router, rendered, rendered_routers, routers
from renderer.builders import edge


def _k8s_authelia_config() -> dict:
    rendered = render_role_template("authelia", "config-secret.yaml")
    doc: dict = as_object(yaml_fast.safe_load(rendered), "config-secret.yaml")
    return as_object(
        yaml_fast.safe_load(doc["stringData"]["configuration.yml"]),
        "configuration.yml",
    )


def test_k8s_authelia_database_is_on_its_own_volume():
    """Two Authelias writing one SQLite file corrupt it.

    The database must live under the mount backed by the PVC.
    """
    db_path = _k8s_authelia_config()["storage"]["local"]["path"]
    assert db_path.startswith("/config/")

    deployment: dict = as_object(
        yaml_fast.safe_load(render_role_template("authelia", "deployment.yaml")),
        "authelia deployment.yaml",
    )
    spec = deployment["spec"]["template"]["spec"]
    mount = next(
        m
        for m in spec["containers"][0]["volumeMounts"]
        if db_path.startswith(m["mountPath"] + "/")
    )
    volume = next(v for v in spec["volumes"] if v["name"] == mount["name"])
    assert "persistentVolumeClaim" in volume, (
        f"{db_path} is backed by {volume} — an emptyDir loses every TOTP enrolment on restart"
    )


@pytest.mark.parametrize(
    "name",
    [
        "bento-pdf",
        "longhorn-ui",
        "peanut",
        "pihole",
        "prowlarr",
        "qbittorrent",
        "slskd",
        "speedtest",
        "texbrain",
        "wg-easy",
        "zigbee2mqtt",
    ],
)
def test_a_route_ruled_lan_only_renders_no_public_host_with_public_routes_on(name):
    """The operator ruled each of these LAN-only: WireGuard covers remote use."""
    domain = "example.com"
    entry = next(c for c in _k8s_entries() if c["name"] == name)
    hosts = []
    files = _route_files(entry, domain=domain, k8s_public_route=True)
    for docs in files.values():
        for doc in docs:
            for route in doc["spec"]["routes"]:
                hosts += re.findall(r"Host\(`([^`]+)`\)", route["match"])
    assert f"{entry['hostname']}.local.{domain}" in hosts, hosts
    public = [h for h in hosts if not h.endswith(f".local.{domain}")]
    assert not public, f"{name} answers {public} on the public domain"


def test_grafana_obeys_the_entrys_public_route():
    """Its Service is not named after its entry, and the docs read the entry alone."""
    entry = next(c for c in _k8s_entries() if c["name"] == "observability")
    context = _role_context("observability", k8s_public_route=True)

    def routes(**keys) -> list[str]:
        item = {**context, "container_item": {**entry, **keys}}
        built = edge.default_ingressroutes(item, service="grafana")
        return [doc["metadata"]["name"] for doc in built]

    assert routes() == ["grafana", "grafana-public"]
    assert routes(public_route=False) == ["grafana"]


def test_bridge_bypass_local_opens_the_prefix_on_the_local_name():
    entry = next(c for c in _k8s_entries() if c["name"] == "navidrome")
    context = _role_context("navidrome", k8s_public_route=False)

    def specs(**keys) -> dict[str, dict]:
        item = {**context, "container_item": {**entry, **keys}}
        built = edge.default_ingressroutes(
            item, rate_limit="lan-limit", public_rate_limit="public-limit"
        )
        return {doc["metadata"]["name"]: doc["spec"] for doc in built}

    assert list(specs(bridge_bypass_local=False)) == ["navidrome"]
    found = specs()
    assert list(found) == ["navidrome", "navidrome-local-rest"]
    [route] = found["navidrome-local-rest"]["routes"]
    assert route["match"] == (
        f"Host(`navidrome.local.{context['domain']}`) && PathPrefix(`/rest/`)"
    )
    assert route["priority"] == 100
    assert [m["name"] for m in route["middlewares"]] == ["lan-limit", "session-strip"]
    assert found["navidrome-local-rest"]["tls"] == found["navidrome"]["tls"]


def test_only_a_route_with_a_host_names_a_tls_option_and_none_is_called_default():
    """Traefik registers a TLSOption named `default` as its global default, so a route that names
    it, like one that names an absent option, builds no router."""
    options = rendered("TLSOption")
    assert "default" not in {name for _ns, name in options}
    routes = [r for r in rendered_routers() if "https" in r.entry_points]
    hosted = [r for r in routes if r.local_hosts or r.public_hosts]
    assert "grafana" in {r.name for r in hosted}
    assert not {r.name for r in hosted if r.tls_option not in options}
    # Under `core.strictTLSOptions` Traefik disables a router with no Host that names an option.
    hostless = [r for r in routes if r not in hosted]
    assert "traefik-edge-selfcheck" in {r.name for r in hostless}
    assert not {r.name for r in hostless if r.tls_option}


def _api_routes(found: Iterable[Router]) -> list[str]:
    """Each router that reaches `api@internal`.

    `/api/http/routers` answers with every router's `rule` string verbatim, and the file-provider
    routers of the livesync gate hold `livesync_sync_token` and the `homelab_mcp_token` bearer in
    `Header()` matchers, so a route to the API reads both credentials back.
    """
    return [r.name for r in found if any("api@" in s for s in r.services)]


def test_traefik_serves_no_api_and_no_route_reaches_it():
    assert "api" not in traefik_static_config()
    found = rendered_routers()
    assert "traefik-edge-selfcheck" in {
        r.name for r in found if "ping@internal" in r.services
    }
    assert not _api_routes(found)


def test_a_route_to_the_traefik_api_is_flagged():
    route = {
        "match": "Host(`traefik.local.example.com`)",
        "services": [{"name": "api@internal", "kind": "TraefikService"}],
    }
    doc = {
        "kind": "IngressRoute",
        "metadata": {"name": "x", "namespace": "homelab"},
        "spec": {"routes": [route]},
    }
    assert _api_routes(routers([("traefik", "x.yaml", doc)])) == ["x"]


_MATCHER = re.compile(r"(\w+)\(([^()]*)\)")


def _rule_matches(rule: str, request: dict) -> bool:
    """Evaluate a Traefik v3 rule made of the matchers the longhorn-ui routes use."""
    origin = request["origin"]

    def evaluate(found: re.Match[str]) -> str:
        name, args = found[1], re.findall(r"`([^`]*)`", found[2])
        match name:
            case "Host":
                return str(request["host"] == args[0])
            case "Method":
                return str(request["method"] == args[0])
            case "Path":
                return str(request["path"] == args[0])
            case "ClientIP":
                return str(
                    ipaddress.ip_address(request["client"])
                    in ipaddress.ip_network(args[0])
                )
            case "Header":
                return str(origin == args[1])
            case "HeaderRegexp":
                return str(
                    origin is not None and re.search(args[1], origin) is not None
                )
        raise AssertionError(f"no evaluation for the matcher {name} in {rule}")

    expression = _MATCHER.sub(evaluate, rule)
    for traefik, python in (("&&", " and "), ("||", " or "), ("!", " not ")):
        expression = expression.replace(traefik, python)
    return eval(expression.strip())


def _host_in(subnet_var: str) -> str:
    """One address of the range the shared var `subnet_var` names."""
    return str(ipaddress.ip_network(ALL_VARS_VALUES[subnet_var])[20])


def _longhorn_router(
    path: str, *, method="GET", client: str | None = None, origin: str | None = None
) -> str | None:
    """The IngressRoute that serves a request on longhorn's LAN name, or None for a 404."""
    host = f"longhorn.local.{ALL_VARS_VALUES['domain']}"
    request = {
        "host": host,
        "path": path,
        "method": method,
        "client": client or _host_in("k3s_pod_cidr"),
        "origin": origin,
    }
    matching = [
        (route.get("priority", len(route["match"])), doc["metadata"]["name"])
        for _role, _template, doc in rendered_role_docs("longhorn-ui")
        if doc["kind"] == "IngressRoute"
        for route in doc["spec"]["routes"]
        if _rule_matches(route["match"], request)
    ]
    return max(matching)[1] if matching else None


def test_a_pod_reads_the_longhorn_node_list_with_no_sign_in_and_nothing_else():
    """Homepage's widget GETs `<provider url>/v1/nodes` and sends no Origin."""
    [secret] = [
        doc
        for _role, _template, doc in rendered_role_docs("homepage")
        if doc["kind"] == "Secret"
    ]
    settings = as_object(
        yaml_fast.safe_load(secret["stringData"]["settings.yaml"]), "settings.yaml"
    )
    providers = as_object(settings["providers"], "providers")
    url = as_object(providers["longhorn"], "providers.longhorn")["url"]
    assert url == f"https://longhorn.local.{ALL_VARS_VALUES['domain']}"

    assert _longhorn_router("/v1/nodes") == "longhorn-ui-monitoring"
    # Each of these goes to the route that asks for a sign-in.
    assert _longhorn_router("/v1/volumes") == "longhorn-ui"
    assert _longhorn_router("/v1/nodes/daniel-box") == "longhorn-ui"
    assert _longhorn_router("/v1/nodes", method="DELETE") == "longhorn-ui"
    lan = _host_in("lan_subnet")
    assert _longhorn_router("/v1/nodes", client=lan) == "longhorn-ui"


def test_the_longhorn_page_route_matches_its_own_origin_or_none():
    own = f"https://longhorn.local.{ALL_VARS_VALUES['domain']}"
    browser = {"client": _host_in("lan_subnet")}
    socket = "/v1/ws/1s/volumes"
    assert _longhorn_router("/", **browser) == "longhorn-ui"
    assert _longhorn_router(socket, origin=own, **browser) == "longhorn-ui"
    for origin in (f"https://grafana.local.{ALL_VARS_VALUES['domain']}", "null", ""):
        assert _longhorn_router(socket, origin=origin, **browser) is None
        assert _longhorn_router("/v1/volumes", method="POST", origin=origin) is None
