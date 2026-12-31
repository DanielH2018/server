"""Every public Host router requires Cloudflare's origin-pull client certificate; no `.local.` one does.

A client that reaches the origin IP directly can send a public `Host: x.<domain>` and skip
Cloudflare's WAF. The netpol admits only `cloudflare_ips` on :8443, but that list admits
any source inside Cloudflare's ranges whether or not the connection is Cloudflare's.
Under Authenticated Origin Pulls, Cloudflare presents a client certificate on every origin
connection, and the `cloudflare-origin-pull` TLSOption (traefik's builder_lib/middlewares.py)
requires and verifies one, which proves that a request came through Cloudflare. Traefik picks
TLS options by SNI, so the public and `.local.` hosts sit on separate IngressRoute objects and
only the public one names the option — a LAN or WireGuard client holds no certificate.

The invariant is per HOST, not per object:

- a router matching a public Host names `cloudflare-origin-pull`, and a router matching a
  `.local.` Host names something else — Traefik's SNI check answers 421 when Host and SNI map
  to different options, so a `.local.` router on the origin-pull option would demand the
  certificate of every LAN client. Traefik disables each router of a host whose routers name
  different options (`core.strictTLSOptions`), so a name in two namespaces counts as two
  options;
- the option a router names is rendered as a TLSOption in the router's own namespace, with the
  CA Secret it reads in that same namespace (`allowCrossNamespace` is off);
- the origin-pull option is `modern` plus clientAuth, so the public name keeps the protocol
  floor and cipher policy of the `.local.` one.

Run: uv run pytest tests/k8s/edge/test_public_routes_require_cloudflare_origin_pull.py
"""

from collections.abc import Iterable

import pytest
from _routers import PUBLIC_ROUTERS, Ref, Router, rendered, rendered_routers

from _k8s_render import traefik_static_config

ORIGIN_PULL = "cloudflare-origin-pull"
CA_SECRET = "cloudflare-origin-pull-ca"

# `.local.` routers the walk must find, so the negative half is not vacuous either.
REQUIRED_LOCAL_ROUTERS = frozenset({"karakeep", "grafana", "livesync-probe"})
# Namespaces that must render both the option and its CA Secret.
REQUIRED_NAMESPACES = frozenset({"homelab", "observability"})


def _option_problem(router: Router, options: set[Ref]) -> str | None:
    """Why a router's Host rule and its TLS options disagree, or None.

    Args:
        router: the router.
        options: every (namespace, name) the tree renders a TLSOption for.
    """
    match, local, public = router.match, router.local_hosts, router.public_hosts
    if not local and not public:
        return None
    if local and public:
        return f"{match!r} mixes public and .local. hosts, which need different TLS options"
    if router.tls_option is None:
        return f"{match!r} names no TLS options"
    ns, name = router.tls_option
    if (ns, name) not in options:
        return f"{match!r} names TLS options {name}, which nothing renders in namespace {ns}"
    if public and name != ORIGIN_PULL:
        return f"{match!r} is a public host but names {name}, which requires no client certificate"
    if local and name == ORIGIN_PULL:
        return f"{match!r} is a .local. host but names {ORIGIN_PULL}, so LAN clients would need a certificate"
    return None


def _split_hosts(routers: Iterable[Router]) -> dict[str, set[Ref | None]]:
    """Each host whose https routers name more than one TLS option, with those options."""
    options: dict[str, set[Ref | None]] = {}
    for router in routers:
        if "https" in router.entry_points:
            for host in router.local_hosts | router.public_hosts:
                options.setdefault(host, set()).add(router.tls_option)
    return {host: found for host, found in options.items() if len(found) > 1}


def test_traefik_disables_conflicting_tls_options_and_no_rendered_host_has_them():
    assert traefik_static_config()["core"]["strictTLSOptions"] is True
    assert not _split_hosts(rendered_routers())


def test_one_option_name_from_two_namespaces_is_flagged():
    routers = [
        Router("a", _LOCAL, tls_option=(ns, "modern"), entry_points=("https",))
        for ns in ("homelab", "observability")
    ]
    assert _split_hosts(routers)


def test_every_rendered_router_pairs_its_host_with_the_matching_tls_option():
    options, found = set(rendered("TLSOption")), rendered_routers()
    problems = [
        f"{r.role}/{r.name}: {problem}"
        for r in found
        if (problem := _option_problem(r, options))
    ]
    assert not problems, "\n".join(problems)
    assert PUBLIC_ROUTERS <= {r.name for r in found if r.public_hosts}
    assert REQUIRED_LOCAL_ROUTERS <= {r.name for r in found if r.local_hosts}


def test_the_origin_pull_option_is_modern_plus_client_auth():
    """Same protocol floor and ciphers on the public name; only the client-cert demand differs."""
    options = rendered("TLSOption")
    secrets = rendered("Secret")
    seen: set[str] = set()
    for (namespace, name), doc in options.items():
        if name != ORIGIN_PULL:
            continue
        seen.add(namespace)
        modern = options[(namespace, "modern")]["spec"]
        spec = doc["spec"]
        assert spec["clientAuth"] == {
            "secretNames": [CA_SECRET],
            "clientAuthType": "RequireAndVerifyClientCert",
        }, f"{namespace}: {spec['clientAuth']}"
        assert {k: v for k, v in spec.items() if k != "clientAuth"} == modern, (
            f"{namespace}: {ORIGIN_PULL} and modern disagree on something other than clientAuth"
        )
        ca = secrets.get((namespace, CA_SECRET))
        assert ca is not None, (
            f"{namespace}: no {CA_SECRET} Secret rendered beside the option"
        )
        assert "-----BEGIN CERTIFICATE-----" in ca["stringData"]["tls.ca"], namespace
    assert REQUIRED_NAMESPACES <= seen, sorted(REQUIRED_NAMESPACES - seen)


_PUBLIC, _LOCAL = "Host(`x.example.com`)", "Host(`x.local.example.com`)"


@pytest.mark.parametrize(
    ("match", "option"),
    [
        pytest.param(_PUBLIC, ("homelab", "modern"), id="public-host-plain-option"),
        pytest.param(_LOCAL, ("homelab", ORIGIN_PULL), id="lan-host-needs-certificate"),
        pytest.param(
            f"{_PUBLIC} || {_LOCAL}", ("homelab", ORIGIN_PULL), id="both-hosts"
        ),
        pytest.param(_PUBLIC, None, id="no-option"),
        # The right name in a namespace that renders no copy of it.
        pytest.param(
            _PUBLIC, ("longhorn-system", ORIGIN_PULL), id="not-rendered-there"
        ),
    ],
)
def test_option_guard_rejects_a_mismatched_pair(match: str, option: Ref | None):
    options = {
        ("homelab", "modern"),
        ("homelab", ORIGIN_PULL),
        ("longhorn-system", "modern"),
    }
    assert _option_problem(Router("x", match, tls_option=option), options) is not None
