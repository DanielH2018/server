"""Every namespace that runs a rendered workload has a baseline ingress policy, or a reason.

netpol-baseline's default-deny selects every pod in `homelab` and `observability` that does not
carry the exempt label, and Flux's upstream `allow-egress` selects every pod in `flux-system`.
A workload rendered into a new namespace would sit outside all of them, so the namespace must
bring a policy that selects all its pods, or be listed here with why it does not.
"""

from collections import defaultdict
from collections.abc import Iterable

from _k8s_render import rendered_docs

WORKLOAD_KINDS = frozenset({"Deployment", "DaemonSet", "StatefulSet"})

UNFENCED_NAMESPACES = {
    "kube-system": (
        "k3s's own add-ons run here outside the render, and a default-deny would fence CoreDNS, "
        "which every pod and node resolves through; coredns and dri-device-plugin are the "
        "rendered workloads"
    ),
}


def _selects_every_pod(policy: dict) -> bool:
    """Whether an ingress policy selects every pod but those labelled out of it."""
    spec = policy.get("spec") or {}
    selector = spec.get("podSelector") or {}
    return "Ingress" in (spec.get("policyTypes") or ["Ingress"]) and not selector.get(
        "matchLabels"
    )


def unfenced(docs: Iterable[dict]) -> dict[str, list[str]]:
    """Each namespace whose workloads no every-pod ingress policy selects, with those workloads."""
    workloads: dict[str, list[str]] = defaultdict(list)
    fenced = set()
    for doc in docs:
        namespace = (doc.get("metadata") or {}).get("namespace", "")
        if doc.get("kind") in WORKLOAD_KINDS:
            workloads[namespace].append(doc["metadata"]["name"])
        elif doc.get("kind") == "NetworkPolicy" and _selects_every_pod(doc):
            fenced.add(namespace)
    return {ns: sorted(names) for ns, names in workloads.items() if ns not in fenced}


def test_every_workload_namespace_has_a_baseline_or_a_reason():
    found = unfenced(doc for _role, _template, doc in rendered_docs())
    assert set(found) == set(UNFENCED_NAMESPACES), (
        f"namespaces with workloads and no every-pod ingress policy: {found}; add a baseline "
        "or a reason to UNFENCED_NAMESPACES, and drop a listed namespace that gained one"
    )


def _doc(kind: str, namespace: str, **spec) -> dict:
    return {
        "kind": kind,
        "metadata": {"name": "x", "namespace": namespace},
        "spec": spec,
    }


def test_a_namespace_with_an_every_pod_policy_is_clean():
    docs = [
        _doc("Deployment", "apps"),
        _doc("NetworkPolicy", "apps", podSelector={}, policyTypes=["Ingress"]),
    ]
    assert unfenced(docs) == {}


def test_a_namespace_fenced_only_per_workload_is_flagged():
    docs = [
        _doc("Deployment", "apps"),
        _doc("NetworkPolicy", "apps", podSelector={"matchLabels": {"app": "x"}}),
    ]
    assert unfenced(docs) == {"apps": ["x"]}
