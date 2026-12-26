"""`probe.py health <tag>`: which workloads a deploy tag resolves to, and their pod queries.

A deploy tag names a ROLE, not a workload. The mapping is rendered from the role's own
manifests rather than listed, so these tests are mostly a derived corpus over the whole k8s
tree. `health_render.rendered_docs` parses each role once per process, so every reader of
the full tree lives in this one module (`--dist loadscope` keeps a module on one xdist
worker). The renders themselves come from the run's shared one.

Run: uv run pytest scripts/diagnostics/tests/probe_health/test_probe_health_resolver.py
"""

import collections

from _k8s_render import sharing_tag_renders
from diagnostics.probe_lib import health, health_kubectl, health_render
from diagnostics.probe_lib.health_rollout import Workload
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib import cluster

# The role to workload mapping is derived; what is pinned is the two ways it can silently SHRINK.

_ROLES_WITH_NO_WORKLOAD = {
    "cluster-base": "PriorityClasses, the read-only identity and an inert ConfigMap; no workload",
    "configarr": "a CronJob and its Secret; the sync runs to completion, nothing stays up",
    "deploy-ui": "a selector-less Service, its EndpointSlice and an IngressRoute onto deploy-ui.service on daniel-box",
    "failed-pod-reaper": "two CronJobs, their ConfigMaps and their RBAC; each run completes, nothing stays up",
    "longhorn-backup": "two Secrets, two BackupTargets and the RecurringJobs; `probe.py health` reads the targets' availability instead (health_backup_targets.py)",
    "longhorn-reconcile": "a CronJob, its ConfigMap and its RBAC; the reconcile runs to completion, nothing stays up",
    "longhorn-seed": "a CronJob, its ConfigMap and its RBAC; each seed run completes, nothing stays up",
    "longhorn-restore-drill": "the drill's stamp ConfigMap, and from H2.3d a CronJob that runs to completion; nothing stays up",
    "longhorn-ui": "an IngressRoute, Middleware and TLSOption onto longhorn-system's own UI",
    "media-volume": "a StorageClass, PV, PVC and a one-shot Job — storage, not a workload",
    "netpol-baseline": "NetworkPolicies plus the Job that probes them",
    "tft-dev": "a selector-less Service, its EndpointSlice and an IngressRoute onto homelab-tft-dev.service on daniel-box",
    "traefik-crds": "upstream Traefik's CustomResourceDefinitions, vendored; no workload",
}

# A LOWER bound: a name disappearing is a workload that stopped being gated.
_MULTI_WORKLOAD_ROLES = {
    "observability": {
        "grafana",
        "kube-state-metrics",
        "loki",
        "otel-collector",
        "prometheus",
        "tempo",
    },
    "cloudflare-ddns": {"cloudflare-ddns-direct", "cloudflare-ddns-proxied"},
    "freshrss": {"freshrss", "freshrss-feed-cache"},
    "karakeep": {
        "karakeep",
        "karakeep-chrome",
        "karakeep-meilisearch",
        "karakeep-time-tagger",
    },
    "loki-homelab": {"alloy", "loki-homelab"},
    "n8n": {"n8n", "n8n-runners"},
    "pihole": {"pihole", "pihole-2"},
    "prowlarr": {"flaresolverr", "prowlarr"},
}

_NON_DEFAULT_NAMESPACES = {
    "observability": "observability",
    "dri-device-plugin": "kube-system",
}

_DEFAULT_NS = "homelab"


def _resolved():
    """{role: [(namespace, kind, name)]} for every k8s role the resolver handles."""
    roles = sorted(d.name for d in K8S_ROLES.iterdir() if d.is_dir())
    out = {}
    with sharing_tag_renders(cluster):
        for role in roles:
            targets = health.role_workload_targets(role, _DEFAULT_NS)
            if targets is not None:
                out[role] = targets
    return out


def test_resolver_covers_the_whole_k8s_tree():
    """A resolver that returned None for everything would make every assertion below vacuous
    while leaving the gate on the guess-the-name path it is replacing."""
    resolved = _resolved()
    assert len(resolved) > 40, resolved.keys()
    assert "observability" in resolved and "jellyfin" in resolved


def test_roles_with_no_workload_have_not_grown():
    resolved = _resolved()
    empty = {role for role, targets in resolved.items() if not targets}
    assert empty == set(_ROLES_WITH_NO_WORKLOAD), (
        "a role resolving to no workload is a role probe.py health cannot gate. Add it to "
        "_ROLES_WITH_NO_WORKLOAD with what it declares instead, or give it a workload."
    )


def test_multi_workload_roles_still_resolve_their_siblings():
    resolved = _resolved()
    for role, expected in _MULTI_WORKLOAD_ROLES.items():
        names = {name for _, _, name in resolved[role]}
        assert expected <= names, f"{role} lost {sorted(expected - names)}"


def test_workloads_outside_the_default_namespace_keep_their_own():
    resolved = _resolved()
    for role, namespace in _NON_DEFAULT_NAMESPACES.items():
        namespaces = {ns for ns, _, _ in resolved[role]}
        assert namespaces == {namespace}, f"{role}: {namespaces}"


def test_statefulset_is_resolvable_and_lookupable():
    """No role deploys one today.

    Resolving a kind the kubectl lookup cannot ask for would make the first StatefulSet added read
    as MISSING, so the two sets have to agree.
    """
    assert "StatefulSet" in health_kubectl.WORKLOAD_KINDS
    assert health_kubectl.WORKLOAD_KINDS["StatefulSet"] == "statefulset"
    assert "statefulset" in health_kubectl.k8s_deploy_args(
        "postgres", "homelab", kind="statefulset"
    )


# A selector matching NO pods yields restarts=0, identical to a quiet workload, so a wrong selector
# makes that half silently inert.


def _workload(name, selector, template=None):
    spec = {"selector": {"matchLabels": selector}}
    if template is not None:
        spec["template"] = {"metadata": {"labels": template}}
    return {"metadata": {"name": name}, "spec": spec}


def test_pod_selector_separates_two_instances_sharing_one_selector():
    """The accept half of the pihole fix.

    `spec.selector` is immutable, so both pihole Deployments select `app: pihole` and neither can
    be given a discriminating selector label. The pod template carries `instance:` instead, and
    reading the template is what makes each instance's query match only its own pods.
    """
    shared = {"app": "pihole"}
    one = Workload.from_item(
        _workload("pihole", shared, {"app": "pihole", "instance": "pihole"})
    ).pod_selector
    two = Workload.from_item(
        _workload("pihole-2", shared, {"app": "pihole", "instance": "pihole-2"})
    ).pod_selector
    assert one == "app=pihole,instance=pihole"
    assert two == "app=pihole,instance=pihole-2"
    assert one != two


def test_pod_selector_falls_back_rather_than_matching_every_pod():
    """A workload with no selector is rejected by the k8s API, so this is unreachable — but an
    empty `-l` would query the whole namespace, which is worse than the old guess."""
    assert Workload.from_item({}).pod_selector == ""
    assert "app=pihole-2" in health_kubectl.k8s_pods_args("pihole-2", "homelab", "")


def test_pods_args_prefer_an_explicit_selector():
    argv = health_kubectl.k8s_pods_args("pihole-2", "homelab", "app=pihole")
    assert "app=pihole" in argv and "app=pihole-2" not in argv


def _rendered_workloads():
    """(role, workload doc) for every Deployment/DaemonSet/StatefulSet in the tree."""
    for role_dir in sorted(d for d in K8S_ROLES.iterdir() if d.is_dir()):
        for doc in health_render.rendered_docs(role_dir.name) or []:
            if doc.get("kind") in health_kubectl.WORKLOAD_KINDS:
                yield role_dir.name, doc


def test_every_rendered_workload_yields_a_usable_pod_selector():
    """The tree-wide pin.

    Nothing else connects a manifest's selector to the query the gate runs, and a selector matching
    nothing reads as a healthy quiet workload. An empty result here would send `kubectl get pods -l
    ''` at the whole namespace.
    """
    workloads = list(_rendered_workloads())
    assert len(workloads) > 50, len(workloads)
    for role, doc in workloads:
        name = (doc.get("metadata") or {}).get("name")
        assert Workload.from_item(doc).pod_selector, (
            f"{role}/{name} declares no matchLabels"
        )


def test_no_two_rendered_workloads_share_a_pod_selector():
    """The tree-wide pin.

    Two workloads resolving to the same `-l` expression means each reads the union of both's
    pods, so a restart in either fails the gate for both. The unit tests above pin the pihole
    pair; this one catches the next role that grows a second instance off one pod template.
    """
    by_selector = collections.defaultdict(list)
    for role, doc in _rendered_workloads():
        name = (doc.get("metadata") or {}).get("name")
        by_selector[Workload.from_item(doc).pod_selector].append(f"{role}/{name}")
    shared = {sel: names for sel, names in by_selector.items() if len(names) > 1}
    assert not shared, shared


def test_a_workload_selecting_labels_other_than_its_own_name_still_exists():
    """The reject half.

    `app=<name>` is the naive assumption, and it is right for every workload but one — so a test
    asserting only that the selector is non-empty would pass just as well with the assumption back
    in place. This names the counter-example.
    """
    divergent = {
        (role, (doc.get("metadata") or {}).get("name"))
        for role, doc in _rendered_workloads()
        if Workload.from_item(doc).pod_selector
        != f"app={(doc.get('metadata') or {}).get('name')}"
    }
    assert ("pihole", "pihole-2") in divergent, divergent


# CronJob-only roles have no rollout-checkable workload, which `detach_notify` treats as `skipped`;
# format_cronjob_health closes that gap.
