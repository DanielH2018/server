"""Production routes request the wildcard certificate from a resolver Traefik defines.

`k8s_tls_cert_resolver` names one of the traefik role's `certificatesResolvers`. An empty or
renamed value drops every route to Traefik's self-signed certificate, and browsers are the only
thing that reports it.
"""

import pytest

from _k8s_render import traefik_static_config
from lib.estate import shared_vars
from renderer.builders import edge

_CONTEXT = {
    "domain": "example.com",
    "k8s_namespace": "homelab",
    "k8s_public_route": True,
    "k8s_bridge_client_ip": "10.0.0.161",
    "k8s_tls_cert_resolver": "cloudflare",
    "container_item": {"name": "freshrss", "hostname": "freshrss", "port": 8080},
}


@pytest.mark.parametrize(
    "build",
    [
        lambda: edge.ingressroutes(
            _CONTEXT, "freshrss", "freshrss", 8080, "homelab", public=True
        ),
        lambda: [edge.monitoring_route(_CONTEXT, "/api")],
    ],
    ids=["ingressroutes", "monitoring_route"],
)
def test_a_named_resolver_still_requests_the_wildcard_sans(build):
    """Without both wildcards Traefik requests one certificate per literal Host rule."""
    docs = build()
    assert docs
    for doc in docs:
        tls = doc["spec"]["tls"]
        assert tls["certResolver"] == "cloudflare"
        sans = {san for d in tls["domains"] for san in d["sans"]}
        assert {"*.example.com", "*.local.example.com"} <= sans


def test_production_names_a_resolver_the_static_config_defines():
    resolver = shared_vars()["k8s_tls_cert_resolver"]
    assert resolver
    assert resolver in traefik_static_config()["certificatesResolvers"]
