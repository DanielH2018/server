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
from _probe_health_fixtures import fake_kubectl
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
    "k3s-pi": "daniel-pi5's k3s upgrade Plan; its Job runs to completion, and no deploy waits for it",
    "longhorn-backup": "two Secrets, two BackupTargets and the RecurringJobs; `probe.py health` reads the targets' availability instead (health_backup_targets.py)",
    "longhorn-reconcile": "a CronJob, its ConfigMap and its RBAC; the reconcile runs to completion, nothing stays up",
    "longhorn-seed": "a CronJob, its ConfigMap and its RBAC; each seed run completes, nothing stays up",
    "longhorn-restore-drill": "the drill's stamp ConfigMap, and from H2.3d a CronJob that runs to completion; nothing stays up",
    "longhorn-ui": "an IngressRoute, Middleware and TLSOption onto longhorn-system's own UI",
    "media-volume": "a StorageClass, PV and PVC — storage, not a workload",
    "netpol-baseline": "NetworkPolicies plus the Job that probes them",
    "tft-dev": "a selector-less Service, its EndpointSlice and an IngressRoute onto homelab-tft-dev.service on daniel-box",
    "traefik-crds": "upstream Traefik's CustomResourceDefinitions, vendored; no workload",
    "vaultwarden": "the PVC of the retired app; nothing mounts it",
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


def _pihole(name):
    """The Deployment of one pihole instance: both share a selector, and only labels differ."""
    return {
        "metadata": {"name": name},
        "spec": {
            "selector": {"matchLabels": {"app": "pihole"}},
            "template": {"metadata": {"labels": {"app": "pihole", "instance": name}}},
        },
    }


def test_pod_selector_separates_two_instances_sharing_one_selector():
    """The accept half of the pihole fix.

    `spec.selector` is immutable, so both pihole Deployments select `app: pihole` and neither can
    be given a discriminating selector label. The pod template carries `instance:` instead, and
    reading the template is what makes each instance's query match only its own pods.
    """
    one, two = (Workload.from_item(_pihole(n)) for n in ("pihole", "pihole-2"))
    assert one.pod_selector == "app=pihole,instance=pihole"
    assert two.pod_selector == "app=pihole,instance=pihole-2"


def test_the_gate_reads_only_the_pods_the_workload_itself_labels():
    asked = []

    def answer(args):
        asked.append(args)
        return _pihole("pihole-2") if "deploy" in args else {"items": []}

    health._fetch_workload("pihole-2", "homelab", fake_kubectl(answer))
    assert "app=pihole,instance=pihole-2" in asked[-1]


def _rendered_workloads():
    """(role, workload doc) for every Deployment/DaemonSet/StatefulSet in the tree."""
    for role_dir in sorted(d for d in K8S_ROLES.iterdir() if d.is_dir()):
        for doc in health_render.rendered_docs(role_dir.name) or []:
            if doc.get("kind") in health_kubectl.WORKLOAD_KINDS:
                yield role_dir.name, doc


def test_no_two_rendered_workloads_share_a_pod_selector():
    """The tree-wide pin.

    Two workloads resolving to the same `-l` expression means each reads the union of both's
    pods, so a restart in either fails the gate for both. An empty selector sends the gate to its
    `app=<name>` guess, which is right for every workload but pihole-2.
    """
    by_selector = collections.defaultdict(list)
    for role, doc in _rendered_workloads():
        selector = Workload.from_item(doc).pod_selector
        by_selector[selector].append(f"{role}/{doc['metadata']['name']}")
    assert len(by_selector) > 50, len(by_selector)
    assert "" not in by_selector, by_selector[""]
    assert "pihole/pihole-2" not in by_selector["app=pihole-2"]
    shared = {sel: names for sel, names in by_selector.items() if len(names) > 1}
    assert not shared, shared
