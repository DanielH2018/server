"""Traefik watches one namespace, holds its one Role there, and finds every route there.

A namespace that Traefik watches without a Role fails silently: its informers never sync, so an
IngressRoute there applies cleanly, reports nothing wrong, and the host answers 404. An IngressRoute
in a namespace it does not watch fails the same way. A Role in any other namespace lets Traefik read
every Secret in it.
"""

import pytest


from lib import yaml_fast


from _k8s_render import (
    render_role_template,
    rendered_docs,
    traefik_static_config,
)

_ROLE = "traefik"


def _grants() -> list[dict]:
    """The Role and the RoleBinding, in the order `rbac.yaml` holds them."""
    text = render_role_template(_ROLE, "rbac.yaml")
    docs = [doc for doc in yaml_fast.safe_load_all(text) if isinstance(doc, dict)]
    return [doc for doc in docs if doc["kind"] in ("Role", "RoleBinding")]


def _provider() -> dict:
    return traefik_static_config()["providers"]["kubernetesCRD"]


def test_every_route_and_the_one_role_are_in_the_watched_namespace() -> None:
    granted = [(doc["kind"], doc["metadata"]["namespace"]) for doc in _grants()]
    routed = {
        doc["metadata"]["namespace"]
        for _role, _name, doc in rendered_docs()
        if doc["kind"] == "IngressRoute"
    }
    assert _provider()["namespaces"] == ["homelab"]
    assert granted == [("Role", "homelab"), ("RoleBinding", "homelab")]
    assert routed == {"homelab"}


def test_an_alias_of_another_namespaces_service_is_followed() -> None:
    """Traefik drops a router whose Service is an ExternalName unless the provider allows it,
    and the host then answers 404 with the route applied."""
    aliases = [
        doc["metadata"]["name"]
        for _role, _name, doc in rendered_docs()
        if doc["kind"] == "Service" and doc["spec"].get("type") == "ExternalName"
    ]
    assert sorted(aliases) == ["alertmanager", "grafana", "longhorn-ui", "prometheus"]
    assert _provider()["allowExternalNameServices"] is True


def empty_services_problem(provider: dict) -> str | None:
    """None when the CRD provider keeps a router whose Service has no ready endpoints.

    Dropping that router unmaps its host's TLS options, so a handshake in the window records
    `default` and SNICheck answers that connection 421 for life once the router returns.
    The DECIDED marker in config/traefik.yml.j2 has the mechanism.
    """
    if provider.get("allowEmptyServices") is not True:
        return (
            f"providers.kubernetesCRD.allowEmptyServices is "
            f"{provider.get('allowEmptyServices')!r}; a backend with no ready endpoints then "
            f"drops its router and wedges any connection opened meanwhile on 421 (#2747)"
        )
    return None


def test_empty_services_keep_their_router_is_clean() -> None:
    assert empty_services_problem(_provider()) is None


@pytest.mark.parametrize("provider", [{}, {"allowEmptyServices": False}])
def test_empty_services_dropping_their_router_is_flagged(provider: dict) -> None:
    assert empty_services_problem(provider) is not None


def cluster_scoped_read_problem(provider: dict) -> str | None:
    """None when the CRD provider lists no cluster-scoped resource.

    No ClusterRole is granted, so a provider that lists Nodes would sync no routes.
    """
    if provider.get("disableClusterScopeResources") is not True:
        return (
            f"providers.kubernetesCRD.disableClusterScopeResources is "
            f"{provider.get('disableClusterScopeResources')!r}, and nothing grants a "
            f"cluster-wide read"
        )
    return None


def test_the_provider_reads_no_cluster_scoped_resource_is_clean() -> None:
    assert cluster_scoped_read_problem(_provider()) is None


@pytest.mark.parametrize("provider", [{}, {"disableClusterScopeResources": False}])
def test_a_provider_reading_cluster_scoped_resources_is_flagged(provider: dict) -> None:
    assert cluster_scoped_read_problem(provider) is not None


_PRUNE_LABEL = "kustomize.toolkit.fluxcd.io/prune"


def test_rbac_is_exempt_from_prune() -> None:
    """The tag prunes, so without the label a dropped object or a revert takes a grant the edge
    needs."""
    docs = _grants()
    assert len(docs) == 2
    assert {doc["metadata"]["labels"][_PRUNE_LABEL] for doc in docs} == {"disabled"}
