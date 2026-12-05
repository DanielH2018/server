"""Every router Traefik serves carries forward-auth, or a recorded reason it does not.

Reads the whole render, IngressRoute CRDs and the file-provider routers in traefik's
`traefik-livesync-gate` Secret, so a route in a second template or a hand-written one is
checked too.
"""

import re

import pytest
import yaml

from lib import yaml_fast
from lib.json_types import as_object
from _k8s_render import rendered_docs
from _manifest_guards import _k8s_entries


AUTHELIA_BYPASS_ROUTES = {
    # Native public bypasses on the unsuffixed names.
    "n8n-public-webhook": (
        "External services POST /webhook/ with no session; gating it silently breaks every "
        "registered webhook while the callers keep reporting success."
    ),
    # karakeep's session-less callers are Bearer API-key clients that cannot pass 2FA. Four
    # prefixes, not `/api/`: that width would reach next-auth's /api/auth/* and cookie-authenticated
    # children, where the app password is the only gate.
    "karakeep-public-api-v1": (
        "The REST API; every /api/v1 route sits behind the app's authMiddleware, which 401s "
        "without a valid Bearer key or session."
    ),
    "karakeep-public-api-trpc": (
        "What the extension and the mobile app actually speak; protected procedures 401 "
        "without a key. The public procedures are the account flows (apiKeys.exchange — the "
        "extension's password login — signup, invite, email verify, password reset) and the "
        "public-list reads; every account flow carries the app's own rate limit (3-10 per "
        "window, live only with RATE_LIMITING_ENABLED) and signup is closed by "
        "DISABLE_SIGNUPS. test_karakeep_public_bypass.py requires both."
    ),
    "karakeep-public-api-assets": (
        "Asset upload and download for the mobile app, behind the app's authMiddleware. No "
        "trailing slash: the upload POSTs to exactly /api/assets, and nothing else under "
        "/api/ starts with `assets`."
    ),
    "karakeep-public-api-health": (
        "The mobile app's connection test and online indicator GET exactly /api/health. It "
        "has no gate and needs none: the handler returns a constant body and reads no data. "
        "/api/version stays gated, because it tells the internet which release runs."
    ),
    # navidrome's session-less callers are Subsonic apps, which send credentials on every
    # request and cannot follow an Authelia redirect.
    "navidrome-public-rest": (
        "The Subsonic API; navidrome rejects every /rest/ call without a valid username and "
        "token or password. Its reverse-proxy auth stays off, so no header can stand in for "
        "those credentials (test_navidrome_parked_route.py requires it)."
    ),
}


# Routers that no inventory entry owns and that serve without forward-auth. A `-monitoring`
# IngressRoute needs no row: `monitoring-route-is-lan-host-and-clientip-confined` holds it to a
# `.local.` host and a narrow ClientIP clause.
UNGATED_ROUTES = {
    "traefik-edge-selfcheck": (
        "traefik's startupProbe target, backed by ping@internal; it serves no application."
    ),
    "alertmanager-read": (
        "probe.py's GET-only read of /api/v2/alerts and /api/v2/silences, confined to the LAN "
        "and the node addresses; test_alertmanager_read_route.py guards its shape."
    ),
    "vaultwarden-probe": (
        "The blackbox probe pod's door to exactly Path(`/`), the static web-vault page, on "
        "the .local. host; the account API stays behind the role's source allowlist."
    ),
    "livesync-sync-public": (
        "LiveSync clients send X-Sync-Token, which the rule matches, and cannot pass 2FA; "
        "CouchDB's require_valid_user is the second layer."
    ),
    "livesync-sync-local": "The .local. twin of livesync-sync-public.",
    "livesync-probe": (
        "LAN-only Path(`/`) on the .local. host, so one blackbox probe reaches CouchDB, "
        "which answers 401."
    ),
    "homelab-mcp-local": (
        "LAN-only; the rule matches the bearer token, so a request without it matches no router."
    ),
    "homelab-mcp-probe": "LAN-only /health on the .local. host, for the blackbox probe.",
}

# The startupProbe would 429 under a limiter, and the router reaches only ping@internal.
NO_RATE_LIMIT_ROUTES = {"traefik-edge-selfcheck"}

# The file provider's middleware reference: `<namespace>-<name>@kubernetescrd`.
_CRD_REFERENCE = re.compile(
    r"^(?P<namespace>[a-z0-9-]+?)-(?P<name>[a-z0-9-]+)@kubernetescrd$"
)


def _middleware_name(reference: str, namespace: str) -> str:
    match = _CRD_REFERENCE.match(reference)
    if match and match["namespace"] == namespace:
        return match["name"]
    return reference


def _served_routes(docs) -> list[tuple[str, str, list[str]]]:
    """(role, router name, middleware names) for every router Traefik serves on `https`.

    Reads the IngressRoute CRDs and the file-provider routers in traefik's
    `traefik-livesync-gate` Secret, which no CRD check would see.
    """
    routes = []
    for role, _template, doc in docs:
        name = doc["metadata"]["name"]
        if doc["kind"] == "IngressRoute" and "https" in doc["spec"].get(
            "entryPoints", []
        ):
            for route in doc["spec"]["routes"]:
                middlewares = [m["name"] for m in route.get("middlewares", [])]
                routes.append((role, name, middlewares))
        elif doc["kind"] == "Secret" and name == "traefik-livesync-gate":
            namespace = doc["metadata"]["namespace"]
            config: dict = as_object(
                yaml_fast.safe_load(doc["stringData"]["livesync-gate.yml"]),
                "livesync-gate.yml",
            )
            for router, spec in config["http"]["routers"].items():
                if "https" in spec.get("entryPoints", []):
                    middlewares = [
                        _middleware_name(m, namespace)
                        for m in spec.get("middlewares", [])
                    ]
                    routes.append((role, router, middlewares))
    return routes


def _route_offences(routes, entries) -> list[str]:
    """Each served route that lacks forward-auth or a rate limit without a recorded reason.

    A route without `authelia` passes when its name is in `AUTHELIA_BYPASS_ROUTES` or
    `UNGATED_ROUTES`, ends in `-monitoring`, or is `<entry>` or `<entry>-public` rendered by the
    role of an entry that carries `auth_exempt`. A ClientIP clause in the match exempts
    nothing by itself.
    """
    open_entries = {e["name"] for e in entries if "auth_exempt" in e}
    offences = []
    for role, name, middlewares in routes:
        if name not in NO_RATE_LIMIT_ROUTES and not any(
            m.startswith("rate-limit") for m in middlewares
        ):
            offences.append(f"{name} ({role}) carries no rate-limit middleware")
        if "authelia" in middlewares:
            continue
        owner = name.removesuffix("-public")
        if (
            name in AUTHELIA_BYPASS_ROUTES
            or name in UNGATED_ROUTES
            or name.endswith("-monitoring")
            or (owner == role and owner in open_entries)
        ):
            continue
        offences.append(
            f"{name} ({role}) serves without the authelia middleware and has no recorded reason"
        )
    return offences


def test_every_served_route_carries_forward_auth_or_a_reason():
    """An ungated route returns 200 and looks fine, so the whole render is checked, not a sample."""
    routes = _served_routes(rendered_docs())
    names = {name for _role, name, _m in routes}
    assert {
        "bazarr",
        "traefik-dashboard",
        "livesync-sync-public",
        "alertmanager-read",
    } <= names
    stale = (UNGATED_ROUTES.keys() | AUTHELIA_BYPASS_ROUTES.keys()) - names
    assert not stale, (
        f"reasons recorded for routes that no longer render: {sorted(stale)}"
    )
    assert _route_offences(routes, _k8s_entries()) == []


_OPEN_ENTRY = {"name": "jellyfin", "hostname": "jellyfin", "auth_exempt": "apps"}


def test_an_open_entrys_own_public_route_is_clean():
    route = ("jellyfin", "jellyfin-public", ["rate-limit-proxied"])
    assert _route_offences([route], [_OPEN_ENTRY]) == []


@pytest.mark.parametrize(
    ("route", "offence"),
    [
        (("fixture", "fixture", ["rate-limit"]), "no recorded reason"),
        (("fixture", "fixture", ["authelia"]), "no rate-limit"),
        # Another role's route named after an open entry inherits nothing from it.
        (("karakeep", "jellyfin", ["rate-limit"]), "no recorded reason"),
    ],
)
def test_an_ungated_or_unlimited_route_is_flagged(route, offence):
    assert offence in _route_offences([route], [_OPEN_ENTRY])[0]


def test_a_file_provider_router_without_forward_auth_is_flagged():
    gate = {
        "kind": "Secret",
        "metadata": {"name": "traefik-livesync-gate", "namespace": "homelab"},
        "stringData": {
            "livesync-gate.yml": yaml.safe_dump(
                {
                    "http": {
                        "routers": {
                            "fixture-sync": {
                                "entryPoints": ["https"],
                                "middlewares": ["homelab-rate-limit@kubernetescrd"],
                            }
                        }
                    }
                }
            )
        },
    }
    routes = _served_routes([("traefik", "livesync-gate-secret.yaml.j2", gate)])
    assert routes == [("traefik", "fixture-sync", ["rate-limit"])]
    assert "no recorded reason" in _route_offences(routes, [])[0]
