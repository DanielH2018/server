"""Every rate-limit bucket must belong to one client, on both sides of Cloudflare.

The public `x.<domain>` names are Cloudflare-proxied, so a connection there comes from a
Cloudflare edge and Traefik's default rateLimit keying (the remote address) hands every client
behind that edge one shared 300/min bucket — a guessing loop throttles everyone else and the
attacker rotates edges. `ipStrategy.depth: 1` keys on the client Cloudflare appends to
X-Forwarded-For. The `.local.` names are DNS-only and reached direct, where the remote address
IS the client and no XFF arrives; Traefik's DepthStrategy returns "" for a missing header, so
depth there would pool the whole LAN into one bucket. The two hosts therefore sit on separate
Rules with separate middlewares (scripts/renderer/builders/edge.py:ingressroutes), and this guard keeps
the pairing honest however a route is next hand-rolled:

- a `-proxied` limiter carries depth >= 1 and a plain one carries no sourceCriterion;
- a Rule matching a public Host attaches a `-proxied` limiter, a Rule matching a `.local.`
  Host attaches a plain one, and no Rule mixes the two;
- the limiter a Rule names is rendered as a Middleware in the Rule's own namespace —
  `allowCrossNamespace` is off, so a route in `longhorn-system` flipped to `public=true`
  would name a `rate-limit-proxied` that namespace does not carry, and Traefik drops the
  router with nothing but a log line.

Run: uv run pytest tests/k8s/edge/test_rate_limit_keys_on_the_client.py
"""

import pytest
from _k8s_render import rendered_docs
from _routers import PUBLIC_ROUTERS, Ref, Router, rendered, rendered_routers

# Subset, not equality: a new limiter must not fail, a renamed one must.
REQUIRED_LIMITERS = frozenset(
    {
        "traefik/rate-limit",
        "traefik/rate-limit-login",
        "traefik/rate-limit-login-proxied",
        "traefik/rate-limit-proxied",
        "traefik/rate-limit-public-livesync",
        "traefik/rate-limit-public-livesync-proxied",
        "traefik/rate-limit-tft-assistant",
        "traefik/rate-limit-tft-assistant-proxied",
        "observability/rate-limit",
        "observability/rate-limit-proxied",
    }
)


def _limiter_problem(name: str, rate_limit: dict) -> str | None:
    """Why a rateLimit Middleware's keying does not match its name, or None."""
    depth = (
        (rate_limit.get("sourceCriterion") or {}).get("ipStrategy", {}).get("depth", 0)
    )
    if name.endswith("-proxied"):
        if depth < 1:
            return f"{name} is a -proxied limiter but keys on the remote address (depth {depth})"
    elif "sourceCriterion" in rate_limit:
        return f"{name} keys on a forwarded header, which is '' for a direct client"
    return None


def _keying_problem(router: Router, middlewares: set[Ref]) -> str | None:
    """Why a router's Host rule and its limiter disagree, or None.

    Args:
        router: the router.
        middlewares: every (namespace, name) the tree renders a Middleware for.
    """
    match, local, public = router.match, router.local_hosts, router.public_hosts
    if not local and not public:
        return None
    if local and public:
        return f"{match!r} mixes public and .local. hosts, which need different keying"
    limiters = [ref for ref in router.middlewares if ref[1].startswith("rate-limit")]
    if not limiters:
        return f"{match!r} carries no rate-limit middleware"
    for ns, limiter in limiters:
        if (ns, limiter) not in middlewares:
            return f"{match!r} names {limiter}, which nothing renders in namespace {ns}"
        proxied = limiter.endswith("-proxied")
        if public and not proxied:
            return f"{match!r} is Cloudflare-proxied but {limiter} keys on the edge address"
        if local and proxied:
            return f"{match!r} is reached direct but {limiter} keys on X-Forwarded-For"
    return None


def test_every_rendered_limiter_keys_the_way_its_name_says():
    found: set[str] = set()
    problems: list[str] = []
    for role, _tpl, doc in rendered_docs():
        if doc.get("kind") != "Middleware" or "rateLimit" not in doc.get("spec", {}):
            continue
        name = doc["metadata"]["name"]
        found.add(f"{role}/{name}")
        if problem := _limiter_problem(name, doc["spec"]["rateLimit"]):
            problems.append(f"{role}: {problem}")
    assert not problems, "\n".join(problems)
    assert REQUIRED_LIMITERS <= found, sorted(REQUIRED_LIMITERS - found)


def test_every_rendered_router_pairs_its_host_with_the_matching_limiter():
    middlewares, found = set(rendered("Middleware")), rendered_routers()
    problems = [
        f"{r.role}/{r.name}: {problem}"
        for r in found
        if (problem := _keying_problem(r, middlewares))
    ]
    assert not problems, "\n".join(problems)
    assert PUBLIC_ROUTERS <= {r.name for r in found if r.public_hosts}


@pytest.mark.parametrize("role", ["authelia", "jellyfin"])
def test_a_public_login_page_counts_an_ipv6_network_as_one_client(role: str):
    [router] = [r for r in rendered_routers() if r.role == role and r.public_hosts]
    [limiter] = [ref for ref in router.middlewares if ref[1].startswith("rate-limit")]
    strategy = rendered("Middleware")[limiter]["spec"]["rateLimit"]["sourceCriterion"]
    assert strategy["ipStrategy"] == {"depth": 1, "ipv6Subnet": 56}


@pytest.mark.parametrize(
    ("name", "rate_limit"),
    [
        # A proxied limiter on the remote address.
        ("rate-limit-proxied", {"average": 300, "burst": 150, "period": "1m"}),
        # Depth on the direct limiter.
        (
            "rate-limit",
            {"average": 300, "sourceCriterion": {"ipStrategy": {"depth": 1}}},
        ),
        # excludedIPs is the same '' for a missing header.
        (
            "rate-limit",
            {
                "average": 300,
                "sourceCriterion": {"ipStrategy": {"excludedIPs": ["1.1.1.1"]}},
            },
        ),
    ],
)
def test_limiter_guard_rejects_a_miskeyed_middleware(name, rate_limit):
    assert _limiter_problem(name, rate_limit) is not None


_PUBLIC, _LOCAL = "Host(`x.example.com`)", "Host(`x.local.example.com`)"


@pytest.mark.parametrize(
    ("match", "middleware", "problem"),
    [
        pytest.param(
            f"{_PUBLIC} || {_LOCAL}",
            ("homelab", "rate-limit"),
            "mixes",
            id="both-hosts",
        ),
        pytest.param(
            _PUBLIC, ("homelab", "rate-limit"), "edge address", id="public-plain"
        ),
        pytest.param(
            _LOCAL,
            ("homelab", "rate-limit-proxied"),
            "reached direct",
            id="lan-proxied",
        ),
        pytest.param(
            _PUBLIC, ("homelab", "authelia"), "no rate-limit", id="no-limiter"
        ),
        # The right name, in a namespace that only carries the plain limiter.
        pytest.param(
            _PUBLIC,
            ("longhorn-system", "rate-limit-proxied"),
            "namespace longhorn-system",
            id="not-rendered-there",
        ),
    ],
)
def test_keying_guard_rejects_a_mismatched_pair(
    match: str, middleware: Ref, problem: str
):
    middlewares = {
        ("homelab", "rate-limit"),
        ("homelab", "rate-limit-proxied"),
        ("longhorn-system", "rate-limit"),
    }
    router = Router("x", match, middlewares=(middleware,))
    assert problem in (_keying_problem(router, middlewares) or "")
