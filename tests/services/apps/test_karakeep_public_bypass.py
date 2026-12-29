"""karakeep's public no-Authelia bypass must not reach next-auth.

`bridge_bypass_prefixes` on the karakeep entry renders one forward-auth-free IngressRoute per
prefix on the public hostname, for the browser extension and the mobile app — Bearer API-key
callers that cannot pass 2FA. A bare `/api/` prefix is one segment wider than anything those
callers need: it also matches next-auth's `/api/auth/*` (the app's password login, which the app
does not throttle) and the cookie-authenticated children beside it, leaving the app password as
the only gate on the internet. The prefixes are an allow-list of the key-gated paths and the
constant-body `/api/health`; this guard keeps `/api/auth/` out of it however the list is edited.

These invariants, each a predicate with a passing and a rejecting input, then applied to the
rendered routes behind a non-vacuity assertion:

- **No bypass prefix covers `/api/auth/`.** Traefik's `PathPrefix` is a plain string prefix,
  so `/api/` covers it and `/api/trpc/` does not.
- **The bypass still covers what the clients call.** Dropping one of its prefixes would gate the
  extension's tRPC calls or the mobile upload, which fail silently behind Authelia's 302.
- **The public tRPC procedures are closed and throttled.** `/api/trpc/` also reaches the app's
  public procedures: `users.create` (signup) and `apiKeys.exchange` (password in, API key out).
  The Deployment must set the names the app reads to close signup and enable its rate limiter;
  `DISABLE_NEW_USERS_REGISTRATION` is a name the app ignores.

Run: uv run pytest tests/services/apps/test_karakeep_public_bypass.py
"""

import re

import pytest
from _k8s_render import rendered_docs

# What next-auth answers on in the pinned image (apps/web/app/api/auth/[...nextauth]).
NEXT_AUTH_PATH = "/api/auth/csrf"
CLIENT_PATHS = (
    "/api/trpc/bookmarks.getBookmarks?batch=1",
    "/api/assets",
    "/api/assets/0f3c2e1a-asset-id",
    "/api/health",
)
_PREFIX = re.compile(r"PathPrefix\(`([^`]+)`\)")


def prefix_covers(prefix: str, path: str) -> bool:
    """True when Traefik's PathPrefix(`prefix`) matches `path` — a plain string prefix."""
    return path.startswith(prefix)


def test_the_old_wide_prefix_is_flagged():
    """The bare `/api/` prefix."""
    assert prefix_covers("/api/", NEXT_AUTH_PATH)


# RATE_LIMITING_ENABLED defaults to false upstream, which switches off `apiKeys.exchange`'s own rate
# limit.
REQUIRED_ENV = {"DISABLE_SIGNUPS": "true", "RATE_LIMITING_ENABLED": "true"}


def missing_controls(env: dict[str, str]) -> set[str]:
    """The REQUIRED_ENV names that `env` does not set to "true"."""
    return {name for name, value in REQUIRED_ENV.items() if env.get(name) != value}


def test_the_ignored_signup_variable_is_flagged():
    """A name the app ignores, and no rate limiter."""
    assert missing_controls({"DISABLE_NEW_USERS_REGISTRATION": "true"}) == set(
        REQUIRED_ENV
    )


@pytest.fixture(scope="module")
def bypass_prefixes() -> dict[str, str]:
    """IngressRoute name -> its PathPrefix, for every karakeep route carrying no forward-auth."""
    found: dict[str, str] = {}
    for role, _tpl, doc in rendered_docs():
        if role != "karakeep" or doc.get("kind") != "IngressRoute":
            continue
        for route in doc["spec"]["routes"]:
            if "authelia" in {m["name"] for m in route.get("middlewares", [])}:
                continue
            prefix = _PREFIX.search(route["match"])
            assert prefix, f"route {route['match']!r} carries no PathPrefix"
            found[doc["metadata"]["name"]] = prefix.group(1)
    assert found, "no forward-auth-free karakeep route rendered — the bypass is gone"
    return found


def test_no_bypass_prefix_reaches_next_auth(bypass_prefixes):
    covering = {
        n: p for n, p in bypass_prefixes.items() if prefix_covers(p, NEXT_AUTH_PATH)
    }
    assert not covering, f"public karakeep route(s) reach next-auth: {covering}"


def test_the_bypass_still_covers_every_client_path(bypass_prefixes):
    uncovered = [
        path
        for path in CLIENT_PATHS
        if not any(prefix_covers(p, path) for p in bypass_prefixes.values())
    ]
    assert not uncovered, f"session-less client paths now behind Authelia: {uncovered}"


def _karakeep_container_env() -> dict[str, str]:
    """The karakeep container's env, name -> value, from the rendered Deployment."""
    for role, _tpl, doc in rendered_docs():
        if role != "karakeep" or doc.get("kind") != "Deployment":
            continue
        for container in doc["spec"]["template"]["spec"]["containers"]:
            if container["name"] == "karakeep":
                return {e["name"]: e.get("value") for e in container.get("env", [])}
    raise AssertionError("the karakeep container did not render")


def test_the_public_procedures_are_closed_and_throttled():
    missing = missing_controls(_karakeep_container_env())
    assert not missing, f"karakeep's public tRPC procedures lack: {sorted(missing)}"
