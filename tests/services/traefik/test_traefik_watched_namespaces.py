"""Traefik's two namespace lists must agree, and must hold every namespace a route is in.

`rbac.yaml` renders one namespaced Role per watched namespace; `static-config.yaml`
lists the same set as `providers.kubernetesCRD.namespaces`. Both read one variable,
`traefik_k8s_watched_namespaces`. The agreement is checked on the RENDERED manifests, so it
holds once someone wraps one side in a filter or reintroduces a literal list.

Why the two failure modes are asymmetric, and why the list is per-cluster:

- A namespace Traefik watches but has no Role in fails SILENTLY. Its informers never sync,
  so an IngressRoute there applies cleanly, reports nothing wrong, and the host 404s.
- A Role for a namespace that does not exist fails LOUDLY, at apply time: a cluster whose
  subset lacks observability aborts with `namespaces "observability" not found`, because
  nothing else creates the namespace.
"""

import pytest


from lib import yaml_fast


from _k8s_render import (
    render_role_template,
    rendered_docs,
    traefik_static_config,
)

_ROLE = "traefik"
# The pair below shows both readings follow the variable rather than the template text.
_NARROWED = {"traefik_k8s_watched_namespaces": ["homelab", "longhorn-system"]}


def _render(template: str, overrides: dict | None = None) -> str:
    return render_role_template(_ROLE, template, overrides)


def _role_namespaces(overrides: dict | None = None) -> list[str]:
    """Every namespace rbac.yaml renders a Role for, in order."""
    docs: list[dict] = [
        d
        for d in yaml_fast.safe_load_all(_render("rbac.yaml", overrides))
        if isinstance(d, dict)
    ]
    return [d["metadata"]["namespace"] for d in docs if d.get("kind") == "Role"]


def _provider(overrides: dict | None = None) -> dict:
    return traefik_static_config(overrides)["providers"]["kubernetesCRD"]


def _provider_namespaces(overrides: dict | None = None) -> list[str]:
    return _provider(overrides)["namespaces"]


def disagreements(watched: list[str], granted: list[str]) -> list[str]:
    """The comparison itself, taking its two lists as arguments so the rejecting test below
    can drive it directly. Returns one message per way the pair disagrees; empty means they
    match."""
    unwatched = set(watched) - set(granted)
    ungranted = set(granted) - set(watched)
    out = []
    if unwatched:
        out.append(
            f"Traefik watches {sorted(unwatched)} but rbac.yaml renders no Role there — "
            f"its IngressRoutes will 404 with nothing reported wrong."
        )
    if ungranted:
        out.append(
            f"rbac.yaml renders a Role in {sorted(ungranted)}, which Traefik does not "
            f"watch — an unused grant, and an apply failure if the namespace is absent."
        )
    return out


@pytest.mark.parametrize("overrides", [None, _NARROWED], ids=["prod", "narrowed"])
def test_the_two_namespace_lists_agree(overrides: dict | None) -> None:
    """Both halves at once, on the rendered manifests."""
    problems = disagreements(
        _provider_namespaces(overrides), _role_namespaces(overrides)
    )
    assert not problems, f"with {overrides}: " + " ".join(problems)


def test_every_rendered_route_is_in_a_watched_namespace() -> None:
    """An IngressRoute in an unwatched namespace applies cleanly and its host answers 404.
    A namespace added to the list gives Traefik a Role that reads every Secret in it."""
    routed = {
        doc["metadata"]["namespace"]
        for _role, _name, doc in rendered_docs()
        if doc["kind"] == "IngressRoute"
    }
    assert _provider_namespaces() == ["homelab", "observability"]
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


@pytest.mark.parametrize(
    ("watched", "granted", "expect"),
    [
        (["homelab", "observability"], ["homelab"], "renders no Role there"),
        (["homelab"], ["homelab", "observability"], "does not watch"),
    ],
)
def test_the_comparison_rejects_a_mismatched_pair(
    watched: list[str], granted: list[str], expect: str
) -> None:
    """The rejecting half, driving the SAME function the real test drives.

    A set difference against a list that had silently stopped being read compares two empty
    sets and passes, so the passing side alone cannot tell a working comparison from an inert
    one. Each direction is asserted separately: a check that caught only the loud failure
    would still miss the silent one, which is the expensive one.
    """
    problems = disagreements(watched, granted)
    assert len(problems) == 1
    assert expect in problems[0]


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


@pytest.mark.parametrize("overrides", [None, _NARROWED], ids=["prod", "narrowed"])
def test_empty_services_keep_their_router_is_clean(overrides: dict | None) -> None:
    # fact: k8s/roles/traefik/CLAUDE.md#Client identity and TLS
    assert empty_services_problem(_provider(overrides)) is None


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
    assert cluster_scoped_read_problem(_provider(None)) is None


@pytest.mark.parametrize("provider", [{}, {"disableClusterScopeResources": False}])
def test_a_provider_reading_cluster_scoped_resources_is_flagged(provider: dict) -> None:
    assert cluster_scoped_read_problem(provider) is not None


_PRUNE_LABEL = "kustomize.toolkit.fluxcd.io/prune"
_PER_NAMESPACE = len(["homelab", "observability"])


@pytest.mark.parametrize(
    ("template", "kind", "count"),
    [
        ("rbac.yaml", "Role", _PER_NAMESPACE),
        ("rbac.yaml", "RoleBinding", _PER_NAMESPACE),
    ],
)
def test_rbac_is_exempt_from_prune(template: str, kind: str, count: int) -> None:
    """D5 step 26's traefik bullet: the RBAC carries the prune exemption before the flip
    moves it into traefik's bundle, whose tag prunes, so neither a dropped object nor a
    revert of only that move can prune a grant the edge needs."""
    parsed: list[dict] = [
        d for d in yaml_fast.safe_load_all(_render(template)) if isinstance(d, dict)
    ]
    docs = [d for d in parsed if d.get("kind") == kind]
    assert len(docs) == count, f"{template} renders {len(docs)} {kind} documents"
    unlabelled = [
        d["metadata"].get("namespace", "<cluster>")
        for d in docs
        if (d["metadata"].get("labels") or {}).get(_PRUNE_LABEL) != "disabled"
    ]
    assert not unlabelled, (
        f"{template}'s {kind} lacks {_PRUNE_LABEL}: disabled in {unlabelled}"
    )
