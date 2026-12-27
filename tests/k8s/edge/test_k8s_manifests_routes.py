"""The edge: Authelia's database volume, the LAN-only routes, the TLS options and the dashboard.

Each route renders with its own role's defaults, not group_vars alone: a role may gate its
route on one of them (navidrome renders no route while `navidrome_k8s_replicas` is 0),
and rendering without them raises `UndefinedError` rather than reproducing what deploys.
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import render_role_template
from _manifest_guards import (
    _k8s_entries,
    _route_files,
)
from _routers import rendered, rendered_routers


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
    assert f"{name}.local.{domain}" in hosts, hosts
    public = [h for h in hosts if not h.endswith(f".local.{domain}")]
    assert not public, f"{name} answers {public} on the public domain"


def test_every_route_names_a_rendered_tls_option_and_none_is_called_default():
    """Traefik registers a TLSOption named `default` as its global default, so a route that names
    it, like one that names an absent option, builds no router."""
    options = rendered("TLSOption")
    assert "default" not in {name for _ns, name in options}
    routes = [r for r in rendered_routers() if "https" in r.entry_points]
    assert {"traefik-dashboard", "grafana"} <= {r.name for r in routes}
    assert not {r.name for r in routes if r.tls_option not in options}


def _dashboard_route_match() -> str:
    rendered = render_role_template("traefik", "dashboard-ingressroute.yaml")
    doc: dict = as_object(yaml_fast.safe_load(rendered), "dashboard-ingressroute.yaml")
    return doc["spec"]["routes"][0]["match"]


def _assert_dashboard_match_does_not_serve_api(match: str) -> None:
    """`api@internal` answers `/api/http/routers` with every router's `rule` string verbatim
    — the file-provider routers in the livesync gate's config/livesync-gate.yml.j2 embed
    `livesync_sync_token` and the `homelab_mcp_token` bearer in `Header()` matchers, so a
    match that routes `/api` behind this Authelia session reads every credential back.
    """
    assert "PathPrefix(`/dashboard`)" in match, (
        f"dashboard route match {match!r} does not scope to /dashboard"
    )
    assert "/api" not in match, (
        f"dashboard route match {match!r} routes /api, which reprints the livesync and "
        "MCP credentials embedded in livesync-gate-secret.yaml.j2's Header() rules"
    )


def test_dashboard_route_does_not_serve_api():
    """The rendered dashboard IngressRoute must pass the guard above."""
    _assert_dashboard_match_does_not_serve_api(_dashboard_route_match())


def test_dashboard_route_guard_rejects_an_api_prefix_fixture():
    """Red-proof: a rule shaped like a Host-only route (no PathPrefix at all) or
    the upstream-documented form (`PathPrefix(`/dashboard`) || PathPrefix(`/api`)`) both route
    `/api` and must fail the guard above, not pass it silently.
    """
    for offending_match in [
        "Host(`traefik.local.example.com`)",
        "Host(`traefik.local.example.com`) && "
        "(PathPrefix(`/dashboard`) || PathPrefix(`/api`))",
    ]:
        try:
            _assert_dashboard_match_does_not_serve_api(offending_match)
        except AssertionError:
            continue
        raise AssertionError(
            f"guard accepted {offending_match!r}, which routes /api and should be rejected"
        )
