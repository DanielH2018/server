"""zot's NetworkPolicy admits source-controller, which break-glass promotion reads zot through.

Run: uv run pytest k8s/roles/zot/tests/test_zot_networkpolicy.py
"""

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.render_context import render_context


def _role_context(role: str) -> dict:
    return render_context(K8S_ROLES / role, strict=True)


def _source_controller_pod_labels() -> dict[str, str]:
    components = (K8S_ROLES / "flux" / "files" / "gotk-components.yaml").read_text()
    docs: list[dict] = [
        as_object(d, "gotk-components.yaml")
        for d in yaml_fast.safe_load_all(components)
        if d
    ]
    (deployment,) = [
        d
        for d in docs
        if d["kind"] == "Deployment" and d["metadata"]["name"] == "source-controller"
    ]
    return deployment["spec"]["template"]["metadata"]["labels"]


def test_source_controller_is_admitted_to_zots_port_by_one_peer():
    """The namespace and pod selectors sit in ONE peer, so they AND.

    As two peers they would admit every flux-system pod, and any `app: source-controller` pod
    in zot's own namespace. The labels come from the vendored install, so a Flux regeneration
    that renames either fails here rather than at a break-glass fetch.
    """
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    policies: list[dict] = [
        as_object(d, "networkpolicy.yaml.j2")
        for d in yaml_fast.safe_load_all(
            render_role_template("zot", "networkpolicy.yaml.j2")
        )
        if d
    ]
    (policy,) = policies
    flux_peers = [
        (rule, peer)
        for rule in policy["spec"]["ingress"]
        for peer in rule["from"]
        if "namespaceSelector" in peer
    ]
    assert len(flux_peers) == 1, flux_peers
    rule, peer = flux_peers[0]
    flux_namespace = _role_context("flux")["flux_namespace"]
    assert peer["namespaceSelector"] == {
        "matchLabels": {"kubernetes.io/metadata.name": flux_namespace}
    }
    selector = peer.get("podSelector", {}).get("matchLabels")
    assert selector, (
        f"the flux-system peer selects no pod, so it admits the namespace: {peer}"
    )
    assert selector.items() <= _source_controller_pod_labels().items()
    assert [p["port"] for p in rule["ports"]] == [_role_context("zot")["k8s_zot_port"]]


def test_the_break_glass_repository_is_on_zot_and_outside_every_sync_prefix():
    """A repository under a sync prefix would ask an upstream for the bundle on every miss."""
    # fact: k8s/roles/zot/CLAUDE.md#Notable
    zot = _role_context("zot")
    url = _role_context("flux")["flux_break_glass_url"]
    host, repository = url.removeprefix("oci://").split("/", 1)
    assert host == f"zot.{zot['k8s_namespace']}.svc.cluster.local:{zot['k8s_zot_port']}"
    prefixes = [u["prefix"] for u in zot["k8s_zot_upstreams"]]
    assert prefixes
    assert not any(repository.startswith(f"{p}/") for p in prefixes), repository
