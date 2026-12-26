"""Every pod in the two fenced namespaces is under the baseline policy or exempt from it.

`k8s/roles/netpol-baseline` fences every pod that carries no `netpol-baseline-exempt` label. Its
`label` rollback scope fences the pods that carry `netpol-baseline: enforced` instead, so each pod
carries exactly one of the two.

Read from the rendered POD TEMPLATE, because a NetworkPolicy does not look at a workload's
`spec.selector`.

Run: uv run pytest tests/k8s/edge/test_netpol_baseline_labels.py
"""

from _k8s_render import pod_template, rendered_docs, rendered_role_docs
from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.json_types import as_object

LABEL = ("netpol-baseline", "enforced")
POD_KINDS = {"Deployment", "DaemonSet", "StatefulSet", "CronJob", "Job"}
FENCED_NAMESPACES = {"homelab", "observability"}

# Fenced under the `namespace` scope, and open under the `label` rollback.
UNLABELLED = {
    "longhorn-restore-drill": "the drill pod serves nothing, so it has no port to fence",
}


def _pod_template_labels(doc: dict) -> dict:
    """The labels a Deployment or CronJob actually stamps onto its pods."""
    return (pod_template(doc).get("metadata") or {}).get("labels", {})


def test_every_pod_carries_the_baseline_label_or_the_exemption() -> None:
    carried = {
        doc["metadata"]["name"]: [
            key
            for key, value in (LABEL, EXEMPT_LABEL)
            if _pod_template_labels(doc).get(key) == value
        ]
        for _role, _tpl, doc in rendered_docs()
        if doc["kind"] in POD_KINDS and _namespaced(doc) in FENCED_NAMESPACES
    }
    assert carried["pihole-2"] == carried["prometheus"] == [LABEL[0]]
    assert carried["karakeep-meilisearch"] == [LABEL[0]]
    assert {n for n, labels in carried.items() if len(labels) != 1} == set(UNLABELLED)


# The baseline fences every pod that does not carry `netpol-baseline-exempt`.
EXEMPT_LABEL = ("netpol-baseline-exempt", "true")

_DEFAULTS: dict = as_object(
    yaml_fast.safe_load(
        (K8S_ROLES / "netpol-baseline" / "defaults" / "main.yml").read_text()
    ),
    "netpol-baseline defaults/main.yml",
)
EXEMPT_NAMES = set(_DEFAULTS["netpol_baseline_exempt_workloads"])


def _exempt_workloads() -> set[tuple[str, str]]:
    key, value = EXEMPT_LABEL
    return {
        (role, doc.get("metadata", {}).get("name", "?"))
        for role, _tpl, doc in rendered_docs()
        if doc.get("kind") in POD_KINDS
        and str(_pod_template_labels(doc).get(key, "")).lower() == value
    }


def test_the_exempt_default_names_a_known_member() -> None:
    """Non-vacuity: an empty or renamed default would make the exact-set check below pass on
    two empty sets."""
    assert "karakeep-chrome" in EXEMPT_NAMES


def test_exactly_the_default_exempt_workloads_carry_the_exemption() -> None:
    """Under namespace scope this label is the ONLY way out of the fence.

    A missing entry is a workload about to be widened. An extra entry is a workload fenced by
    nothing at all — the more dangerous direction, and the one a grep for the label cannot tell
    apart from the safe one.
    """
    exempt = {name for _role, name in _exempt_workloads()}
    assert exempt == EXEMPT_NAMES, (
        "the workloads carrying netpol-baseline-exempt no longer match "
        "netpol_baseline_exempt_workloads in k8s/roles/netpol-baseline/defaults/main.yml.\n"
        f"  exempt:   {sorted(exempt)}\n"
        f"  expected: {sorted(EXEMPT_NAMES)}\n"
        "An extra entry is unfenced by everything; a missing one gets the baseline's allow-list "
        "added on top of its own tighter policy."
    )


def _namespaced(doc: dict) -> str:
    return doc.get("metadata", {}).get("namespace", "")


def unselected(workloads: list[tuple[str, dict]], policies: list[dict]) -> set[str]:
    """Names of the (name, pod-producing doc) workloads no policy's `matchLabels` selects.

    Only `matchLabels` selectors count. The baseline selects by `matchExpressions` on the
    exemption label, so it can never be the policy that covers an exempt workload.
    """
    missing = set()
    for name, doc in workloads:
        labels = _pod_template_labels(doc)
        if not any(
            _namespaced(policy) == _namespaced(doc)
            and (wanted := policy["spec"]["podSelector"].get("matchLabels"))
            and wanted.items() <= labels.items()
            for policy in policies
        ):
            missing.add(name)
    return missing


def test_every_exempt_workload_is_selected_by_its_own_policy() -> None:
    """An exempt workload no policy selects is open to every pod in the namespace."""
    # fact: k8s/roles/netpol-baseline/CLAUDE.md#netpol-baseline — default-deny NetworkPolicies for the cluster
    workloads = [
        (doc["metadata"]["name"], doc)
        for _role, _tpl, doc in rendered_docs()
        if doc.get("kind") in POD_KINDS and doc["metadata"]["name"] in EXEMPT_NAMES
    ]
    policies = [
        doc for _r, _t, doc in rendered_docs() if doc.get("kind") == "NetworkPolicy"
    ]
    assert {name for name, _doc in workloads} == EXEMPT_NAMES
    assert unselected(workloads, policies) == set()


def test_an_exempt_workload_only_the_baseline_selects_is_flagged() -> None:
    """The rejecting half: a namespace-wide matchExpressions selector covers nothing here."""
    pod = {
        "kind": "Deployment",
        "metadata": {"name": "chrome", "namespace": "homelab"},
        "spec": {"template": {"metadata": {"labels": {"app": "chrome"}}}},
    }
    baseline = {
        "metadata": {"namespace": "homelab"},
        "spec": {
            "podSelector": {
                "matchExpressions": [{"key": "x", "operator": "DoesNotExist"}]
            }
        },
    }
    own = {
        "metadata": {"namespace": "homelab"},
        "spec": {"podSelector": {"matchLabels": {"app": "chrome"}}},
    }
    elsewhere = {
        "metadata": {"namespace": "observability"},
        "spec": {"podSelector": {"matchLabels": {"app": "chrome"}}},
    }
    assert unselected([("chrome", pod)], [baseline, elsewhere]) == {"chrome"}
    assert unselected([("chrome", pod)], [baseline, own]) == set()


def test_only_traefik_and_homepage_reach_the_longhorn_ui() -> None:
    """Traefik serves the route; homepage's Longhorn widget reads `/v1/nodes` through it."""
    (policy,) = [
        doc
        for _role, _tpl, doc in rendered_role_docs("longhorn")
        if doc.get("kind") == "NetworkPolicy"
        and doc["spec"]["podSelector"].get("matchLabels") == {"app": "longhorn-ui"}
    ]
    (rule,) = policy["spec"]["ingress"]
    peers = {
        (
            peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"],
            peer["podSelector"]["matchLabels"]["app"],
        )
        for peer in rule["from"]
    }
    assert peers == {("homelab", "traefik"), ("homelab", "homepage")}
    assert rule["ports"] == [{"protocol": "TCP", "port": 8000}]
