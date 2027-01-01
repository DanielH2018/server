"""Every router Traefik serves carries forward-auth, or a recorded reason it does not.

And every router removes the sign-in cookies after the gate, except the few that must not.

Reads the whole render, IngressRoute CRDs and the file-provider routers in traefik's
`traefik-livesync-gate` Secret, so a route in a second template or a hand-written one is
checked too.
"""

import pytest

from _manifest_guards import _k8s_entries
from _routers import Ref, Router, rendered, rendered_routers


AUTHELIA_BYPASS_ROUTES = {
    # The `bridge_bypass_prefixes` routes.
    # karakeep's session-less callers are Bearer API-key clients that cannot pass 2FA. Three
    # prefixes, not `/api/`: that width would reach next-auth's /api/auth/* and cookie-authenticated
    # children, where the app password is the only gate.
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
        "those credentials (test_navidrome_manifests.py requires it)."
    ),
    "navidrome-local-rest": (
        "The same Subsonic API on the `.local.` name, so an app can keep its traffic on the "
        "home network. The credential check of navidrome-public-rest stands behind it."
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
        "and the node addresses; test_host_read_doors.py guards its shape."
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

# Routers that pass the sign-in cookies on, by name.
KEEPS_SESSION_COOKIE = {
    "authelia": "The portal, which reads the cookie.",
    "authelia-public": "The portal's public name.",
    "traefik-edge-selfcheck": "Traefik's own ping handler, which reads no cookie.",
}

# The startupProbe would 429 under a limiter, and the router reaches only ping@internal.
NO_RATE_LIMIT_ROUTES = {"traefik-edge-selfcheck"}


def _route_offences(routes: list[Router], entries) -> list[str]:
    """Each served route that lacks forward-auth or a rate limit without a recorded reason.

    A route without `authelia` passes when its name is in `AUTHELIA_BYPASS_ROUTES` or
    `UNGATED_ROUTES`, ends in `-monitoring`, or is `<entry>` or `<entry>-public` rendered by the
    role of an entry that carries `auth_exempt`. A ClientIP clause in the match exempts
    nothing by itself.
    """
    open_entries = {e["name"] for e in entries if "auth_exempt" in e}
    offences = []
    for router in routes:
        role, name = router.role, router.name
        middlewares = [middleware for _ns, middleware in router.middlewares]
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
    routes = [r for r in rendered_routers() if "https" in r.entry_points]
    names = {r.name for r in routes}
    assert {
        "livesync-sync-public",
        "alertmanager-read",
    } <= names
    stale = (UNGATED_ROUTES.keys() | AUTHELIA_BYPASS_ROUTES.keys()) - names
    assert not stale, (
        f"reasons recorded for routes that no longer render: {sorted(stale)}"
    )
    assert _route_offences(routes, _k8s_entries()) == []


_OPEN_ENTRY = {"name": "jellyfin", "hostname": "jellyfin", "auth_exempt": "apps"}


@pytest.mark.parametrize(
    ("role", "name", "middleware", "offence"),
    [
        ("fixture", "fixture", "rate-limit", "no recorded reason"),
        ("fixture", "fixture", "authelia", "no rate-limit"),
        # Another role's route named after an open entry inherits nothing from it.
        ("karakeep", "jellyfin", "rate-limit", "no recorded reason"),
    ],
)
def test_an_ungated_or_unlimited_route_is_flagged(role, name, middleware, offence):
    router = Router(name, role=role, middlewares=(("homelab", middleware),))
    assert offence in _route_offences([router], [_OPEN_ENTRY])[0]


def _strip_offences(routes: list[Router], middlewares: dict[Ref, dict]) -> list[str]:
    """Each router whose backend would receive a sign-in cookie, or whose portal would not.

    A router passes when the strip runs after every forwardAuth of its chain. One in
    `KEEPS_SESSION_COOKIE` passes only without the strip.
    """
    offences = []
    for router in routes:
        kinds = []
        for ref in router.middlewares:
            # A file-provider middleware sets a header (deploy-ui's key) and no Middleware holds it.
            if ref[1].endswith("@file"):
                continue
            spec = middlewares[ref]["spec"]
            members = (spec.get("chain") or {}).get("middlewares")
            for member in [(ref[0], m["name"]) for m in members] if members else [ref]:
                kinds.append(next(iter(middlewares[member]["spec"])))
                if "sessionstrip" in middlewares[member]["spec"].get("plugin", {}):
                    kinds[-1] = "strip"
        if router.name in KEEPS_SESSION_COOKIE:
            if "strip" in kinds:
                offences.append(f"{router.name} removes the cookie its backend reads")
        elif "strip" not in kinds:
            offences.append(f"{router.name} ({router.role}) carries no session-strip")
        elif "forwardAuth" in kinds[kinds.index("strip") :]:
            offences.append(f"{router.name} strips the cookie before forwardAuth")
    return offences


def test_every_router_strips_the_sign_in_cookies_after_the_gate():
    routes = rendered_routers()
    names = {r.name for r in routes}
    assert KEEPS_SESSION_COOKIE.keys() <= names
    assert {"grafana", "longhorn-ui-monitoring", "homelab-mcp-local"} <= names
    assert _strip_offences(routes, rendered("Middleware")) == []


@pytest.mark.parametrize(
    ("name", "chain", "offence"),
    [
        ("app", ["limit"], "no session-strip"),
        ("app", ["limit", "gate"], "no session-strip"),
        ("app", ["strip", "gate"], "before forwardAuth"),
        ("authelia", ["limit", "strip"], "its backend reads"),
    ],
)
def test_a_router_that_mishandles_the_cookie_is_flagged(name, chain, offence):
    specs = {
        "limit": {"rateLimit": {}},
        "strip": {"plugin": {"sessionstrip": {}}},
        "auth": {"forwardAuth": {}},
        "gate": {"chain": {"middlewares": [{"name": "auth"}]}},
    }
    middlewares = {("ns", key): {"spec": spec} for key, spec in specs.items()}
    router = Router(name, middlewares=tuple(("ns", m) for m in chain))
    (found,) = _strip_offences([router], middlewares)
    assert offence in found
