"""Both entrypoints chain the CrowdSec Middleware.

Traefik's startup error lines

    {"level":"error","entryPointName":"http","routerName":"http-to-443@internal",
     "error":"middleware \\"homelab-crowdsec@kubernetescrd\\" does not exist"}

do not show that an internal router cannot resolve a `@kubernetescrd` middleware. The line
lands 0-1s after a "Traefik version" startup line, and a middleware that is really
unresolvable repeats it on every configuration event instead. The reference resolves once the
kubernetesCRD watch delivers, so the chain is live enforcement, and dropping it from the http
entrypoint would reject a banned IP one request later than it is rejected today.
"""

import pytest

from _k8s_render import host_context, traefik_static_config


@pytest.mark.parametrize("entrypoint", ["http", "https"])
def test_the_entrypoint_enforces_crowdsec(entrypoint: str) -> None:
    chain = traefik_static_config()["entryPoints"][entrypoint]["http"]["middlewares"]
    assert f"{host_context()['k8s_namespace']}-crowdsec@kubernetescrd" in chain
