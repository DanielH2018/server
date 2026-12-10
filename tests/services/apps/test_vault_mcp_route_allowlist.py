"""The vault connector's public route admits only Anthropic's egress, and its LAN route has no list.

Traefik matches `ipAllowList.sourceRange` against the address `ipStrategy` picks. On the public
host `depth: 1` picks the client `cloudflare-realip` wrote, while the TCP peer is a Cloudflare
edge, so a list without it refuses every call.
"""

import ipaddress

import pytest

from _k8s_render import rendered_docs

_ALLOWLIST = "vault-mcp-anthropic-only"


def _vault_mcp_docs() -> list[dict]:
    docs = [doc for role, _, doc in rendered_docs() if role == "vault-mcp"]
    assert docs, "the vault-mcp role rendered nothing"
    return docs


def _allowlist() -> dict:
    (mw,) = [
        d
        for d in _vault_mcp_docs()
        if d["kind"] == "Middleware" and d["metadata"]["name"] == _ALLOWLIST
    ]
    return mw["spec"]["ipAllowList"]


def _route_middlewares(name: str) -> list[str]:
    (route,) = [
        d
        for d in _vault_mcp_docs()
        if d["kind"] == "IngressRoute" and d["metadata"]["name"] == name
    ]
    return [m["name"] for r in route["spec"]["routes"] for m in r["middlewares"]]


def _admits(source: str) -> bool:
    address = ipaddress.ip_address(source)
    return any(
        address in ipaddress.ip_network(cidr) for cidr in _allowlist()["sourceRange"]
    )


@pytest.mark.parametrize(
    ("source", "admitted"),
    [
        ("160.79.106.179", True),  # a connector call seen in Traefik's access log
        ("153.61.208.10", True),  # Anthropic's second outbound range
        ("104.16.0.1", False),  # a Cloudflare edge, the TCP peer of every public call
        ("198.51.100.7", False),  # any other internet client
        ("2001:db8::1", False),  # Anthropic lists no outbound IPv6
        ("10.42.0.111", False),  # a pod, which reaches the `.local.` name instead
        ("160.79.112.0", False),  # the first address past the /21
        ("153.61.224.1", False),  # the first address past the /20
    ],
)
def test_the_allowlist_admits_only_anthropics_egress(source, admitted):
    assert _admits(source) is admitted


def test_the_allowlist_reads_the_client_cloudflare_reports():
    assert _allowlist()["ipStrategy"] == {"depth": 1}


def test_only_the_public_route_carries_the_allowlist():
    assert _ALLOWLIST in _route_middlewares("vault-mcp-public")
    assert _ALLOWLIST not in _route_middlewares("vault-mcp")
