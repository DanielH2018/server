"""Every rate-limit bucket belongs to one client, on both sides of Cloudflare.

A connection to a public `x.<domain>` name comes from a Cloudflare edge, and one to a `.local.` name
comes from the client itself. Traefik's own key, the connection's address, would give every client
behind one edge a shared bucket. So a limiter keys on X-Real-Ip, which Traefik writes from the
connection and the `cloudflare-realip` plugin rewrites for a Cloudflare one.
`tests/k8s/edge/test_traefik_cloudflare_realip.py` holds that plugin first in the entrypoint's chain.

The public login limiter is the exception. It counts an IPv6 network as one client, which needs an
`ipStrategy`, and that strategy finds no address on a direct connection. A `.local.` route that named
it would put the whole LAN into one bucket.

Run: uv run pytest tests/k8s/edge/test_rate_limit_keys_on_the_client.py
"""

import pytest
from _routers import PUBLIC_ROUTERS, Ref, Router, rendered, rendered_routers

CLIENT = {"requestHeaderName": "X-Real-Ip"}
NETWORK = {"ipStrategy": {"depth": 1, "ipv6Subnet": 56}}


def _keying_problem(router: Router, keys: dict[Ref, dict | None]) -> str | None:
    """Why a router's limiter does not count each of its clients alone, or None.

    Args:
        router: the router.
        keys: the `sourceCriterion` of each rate limit the tree renders, by (namespace, name).
    """
    if not router.local_hosts and not router.public_hosts:
        return None
    limiters = [ref for ref in router.middlewares if ref[1].startswith("rate-limit")]
    if not limiters:
        return f"{router.match!r} carries no rate-limit middleware"
    for ref in limiters:
        if ref not in keys:
            return f"{router.match!r} names {ref[1]}, which nothing renders in namespace {ref[0]}"
        if keys[ref] == CLIENT or (keys[ref] == NETWORK and not router.local_hosts):
            continue
        return (
            f"{router.match!r} names {ref[1]}, whose key {keys[ref]} is not one client"
        )
    return None


def _keys() -> dict[Ref, dict | None]:
    return {
        ref: doc["spec"]["rateLimit"].get("sourceCriterion")
        for ref, doc in rendered("Middleware").items()
        if "rateLimit" in doc["spec"]
    }


def test_every_rendered_routers_limiter_counts_each_client_alone():
    keys, found = _keys(), rendered_routers()
    problems = [
        f"{r.role}/{r.name}: {problem}"
        for r in found
        if (problem := _keying_problem(r, keys))
    ]
    assert not problems, "\n".join(problems)
    assert PUBLIC_ROUTERS <= {r.name for r in found if r.public_hosts}


@pytest.mark.parametrize("role", ["authelia", "jellyfin"])
def test_a_public_login_page_counts_an_ipv6_network_as_one_client(role: str):
    [router] = [r for r in rendered_routers() if r.role == role and r.public_hosts]
    [limiter] = [ref for ref in router.middlewares if ref[1].startswith("rate-limit")]
    assert _keys()[limiter] == NETWORK


_PUBLIC, _LOCAL = "Host(`x.example.com`)", "Host(`x.local.example.com`)"


@pytest.mark.parametrize(
    ("match", "middleware", "problem"),
    [
        pytest.param(_PUBLIC, "rate-limit-bare", "not one client", id="edge-address"),
        pytest.param(_LOCAL, "rate-limit-network", "not one client", id="lan-pooled"),
        pytest.param(_PUBLIC, "authelia", "no rate-limit", id="no-limiter"),
        pytest.param(_PUBLIC, "rate-limit-gone", "nothing renders", id="not-rendered"),
    ],
)
def test_keying_guard_rejects_a_route_that_pools_clients(match, middleware, problem):
    keys = {("ns", "rate-limit-bare"): None, ("ns", "rate-limit-network"): NETWORK}
    router = Router("x", match, middlewares=(("ns", middleware),))
    assert problem in (_keying_problem(router, keys) or "")
