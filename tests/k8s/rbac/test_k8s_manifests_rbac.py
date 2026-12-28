"""Read-only RBAC: the ServiceAccount Claude uses, and the two dashboards that bind like it.

The read-only ClusterRole is the reason Ansible is the only write path to this cluster, so a
widened verb or a binding to a writing role is a silent privilege grant. Headlamp and the
homepage Kubernetes widget carry their own cluster identities and are held to the same rule.
"""

import copy

from deploy_tools.runbook_gates_lib import etcd_restore
from lib.estate import shared_vars
from _k8s_render import rendered_docs
from _manifest_guards import _role_context
from _script_rbac import role_docs

READ_VERBS = {"get", "list", "watch"}


def _readonly_rbac_docs() -> list[dict]:
    return role_docs("cluster-base", "readonly-rbac.yaml")


def _readonly_rules() -> list[dict]:
    return [
        rule
        for doc in _readonly_rbac_docs()
        if doc["kind"] == "ClusterRole"
        for rule in doc["rules"]
    ]


# `secrets` is every credential: the built-in `view` role excludes it and the additive role must not
# put it back.
FORBIDDEN_RESOURCES = {"secrets", "pods/exec", "pods/attach", "pods/portforward"}


def _grant_violations(rules: list[dict]) -> list[str]:
    """Every way a rule list exceeds read-only. Empty means the ceiling holds."""
    problems = []
    for rule in rules:
        groups = set(rule.get("apiGroups", []))
        named = set(rule.get("resources", []))
        extra = set(rule.get("verbs", [])) - READ_VERBS
        if extra:
            problems.append(f"verbs {sorted(extra)} on {sorted(named)}")
        if named & FORBIDDEN_RESOURCES:
            problems.append(f"resource {sorted(named & FORBIDDEN_RESOURCES)}")
        # A bare wildcard over the core group sweeps secrets back in without naming them.
        if "*" in named and ("" in groups or "*" in groups):
            problems.append(f"wildcard resources over apiGroups {sorted(groups)}")
        # A proxy subresource makes an HTTP request as the API server: a proxy grant must name its
        # target (Headlamp: `prometheus:9090`).
        proxied = {r for r in named if r.endswith("/proxy")}
        if proxied and not rule.get("resourceNames"):
            problems.append(f"unpinned proxy grant on {sorted(proxied)}")
    return problems


def test_readonly_role_stays_read_only():
    assert _grant_violations(_readonly_rules()) == []


def _wildcard_groups(docs: list[dict]) -> set[str]:
    """The API groups a set of ClusterRoles reads every resource of."""
    return {
        group
        for doc in docs
        if doc["kind"] == "ClusterRole"
        for rule in doc["rules"]
        if rule["resources"] == ["*"]
        for group in rule["apiGroups"]
    }


def test_headlamp_and_the_shell_identity_read_the_clusters_crd_groups():
    shell = _wildcard_groups(_readonly_rbac_docs())
    dashboard = _wildcard_groups(_headlamp_rbac_docs())
    assert {"helm.cattle.io", "upgrade.cattle.io"} <= shell
    assert shell <= dashboard


def test_headlamp_is_allowed_the_two_lists_its_workloads_page_asks_for():
    """The page hides "not found" for these two kinds and shows a notice for "forbidden"."""
    dashboard = _wildcard_groups(_headlamp_rbac_docs())
    assert {"jobset.x-k8s.io", "leaderworkerset.x-k8s.io"} <= dashboard


def test_the_read_only_check_rejects_a_widened_role():
    """The guard above only means something if it fails on a role that oversteps.

    These are the three shapes a widening actually takes — a write verb, a named secret read, and a
    wildcard that never says "secrets" out loud.
    """
    for rule in (
        {"apiGroups": [""], "resources": ["pods"], "verbs": ["get", "delete"]},
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["*"], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["get"]},
        {"apiGroups": [""], "resources": ["services/proxy"], "verbs": ["get"]},
    ):
        assert _grant_violations([rule]), f"widening not caught: {rule}"


def _lease_grant_docs() -> dict[str, dict]:
    return {
        d["kind"]: d
        for d in _readonly_rbac_docs()
        if d["metadata"].get("name") == "homelab-readonly-kcm-lease"
    }


def test_the_lease_role_grants_one_named_lease_to_the_readonly_account():
    """H6.3b: the server-restart guard reads `kube-controller-manager`, and nothing else."""
    docs = _lease_grant_docs()
    assert sorted(docs) == ["Role", "RoleBinding"]
    role, binding = docs["Role"], docs["RoleBinding"]
    assert role["metadata"]["namespace"] == binding["metadata"]["namespace"]
    assert role["metadata"]["namespace"] == "kube-system"
    [rule] = role["rules"]
    assert rule["apiGroups"] == ["coordination.k8s.io"]
    assert rule["resources"] == ["leases"]
    assert rule["resourceNames"] == ["kube-controller-manager"]
    assert rule["verbs"] == ["get"]
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    [subject] = binding["subjects"]
    assert subject["name"] == shared_vars()["k3s_readonly_sa_name"]
    assert subject["namespace"] == shared_vars()["k3s_readonly_sa_namespace"]


def _headlamp_rbac_docs() -> list[dict]:
    """Both of headlamp's RBAC files: the cluster identity and the observability proxy grant."""
    return [
        doc
        for name in ("rbac.yaml", "rbac-observability.yaml")
        for doc in role_docs("headlamp", name)
    ]


def test_headlamp_cluster_identity_stays_read_only():
    """Headlamp runs with `-unsafe-use-service-account-token`, so it never asks the browser
    for a credential — every request that gets past Authelia acts as this ServiceAccount, and
    the ClusterIP Service is reachable from any pod besides. The SA's ceiling is therefore the
    dashboard's security boundary, not a defence-in-depth layer, and it gets the same guard as
    the shell's homelab-readonly identity above."""
    rules = [
        rule
        for doc in _headlamp_rbac_docs()
        if doc["kind"] in {"ClusterRole", "Role"}
        for rule in doc["rules"]
    ]
    assert rules, "no ClusterRole rendered"
    assert _grant_violations(rules) == []


def test_headlamp_binds_only_to_read_only_cluster_roles():
    """A roleRef pointing anywhere else routes around the rule audit above.

    Upstream's Helm chart binds `cluster-admin` — copying a fragment of it back in is the realistic
    mistake. The one namespaced binding is the Prometheus proxy grant, audited above like the
    ClusterRoles; a second RoleBinding needs its own reason here.
    """
    allowed = {"view", "headlamp-cluster-read"}
    bindings = [d for d in _headlamp_rbac_docs() if d["kind"] == "ClusterRoleBinding"]
    assert bindings, "no ClusterRoleBinding rendered"
    for binding in bindings:
        name = binding["roleRef"]["name"]
        assert name in allowed, f"{binding['metadata']['name']} binds to '{name}'"
    role_bindings = [d for d in _headlamp_rbac_docs() if d["kind"] == "RoleBinding"]
    assert [b["roleRef"]["name"] for b in role_bindings] == [
        "headlamp-prometheus-proxy"
    ]
    assert role_bindings[0]["roleRef"]["kind"] == "Role"


# Named, not counted: the failure is a binding that keeps the ServiceAccount and loses the Group,
# which a count would not show.
HEADLAMP_BINDINGS = frozenset(
    {"headlamp-view", "headlamp-cluster-read", "headlamp-prometheus-proxy"}
)


def _bindings_missing_the_oidc_group(docs: list[dict], group: str) -> list[str]:
    """Bindings that grant the ServiceAccount something the OIDC Group does not get.

    Every name returned is a resource an OIDC login cannot see. Empty means the two identities
    have the same view.
    """
    missing = []
    for doc in docs:
        if doc.get("kind") not in {"ClusterRoleBinding", "RoleBinding"}:
            continue
        subjects = doc.get("subjects", [])
        has_sa = any(
            s.get("kind") == "ServiceAccount" and s.get("name") == "headlamp"
            for s in subjects
        )
        has_group = any(
            s.get("kind") == "Group" and s.get("name") == group for s in subjects
        )
        if has_sa and not has_group:
            missing.append(doc["metadata"]["name"])
    return missing


def test_headlamp_oidc_group_is_bound_wherever_the_serviceaccount_is():
    """The OIDC identity must see exactly what the ServiceAccount sees.

    Headlamp under OIDC forwards the browser's `id_token` and the API server authorises it, so
    the login arrives as a `User` in a `Group` and carries none of the SA's RBAC. A binding the
    Group is missing from is a resource list that comes back Forbidden — which the UI renders as
    an empty cluster, with a successful login in front of it and nothing in any log.
    """
    docs = _headlamp_rbac_docs()
    group = _role_context("headlamp")["headlamp_k8s_oidc_group"]
    bound = {
        doc["metadata"]["name"]
        for doc in docs
        if doc.get("kind") in {"ClusterRoleBinding", "RoleBinding"}
    }
    assert HEADLAMP_BINDINGS <= bound, (
        f"bindings went missing: {HEADLAMP_BINDINGS - bound}"
    )
    assert _bindings_missing_the_oidc_group(docs, group) == []


def test_the_oidc_group_check_rejects_a_binding_that_drops_the_group():
    """The rejecting half. Without it the check above passes on a template with no Group at
    all — every binding trivially satisfies "has the SA and the Group" once nothing has either.
    """
    docs = copy.deepcopy(_headlamp_rbac_docs())
    group = _role_context("headlamp")["headlamp_k8s_oidc_group"]
    victim = next(d for d in docs if d["metadata"]["name"] == "headlamp-view")
    victim["subjects"] = [s for s in victim["subjects"] if s.get("kind") != "Group"]
    assert _bindings_missing_the_oidc_group(docs, group) == ["headlamp-view"]


def test_homepage_cluster_identity_stays_read_only() -> None:
    """The dashboard looks the same with a write grant on its ServiceAccount."""
    rules = [
        rule
        for doc in role_docs("homepage", "rbac.yaml")
        if doc["kind"] in {"ClusterRole", "Role"}
        for rule in doc["rules"]
    ]
    assert rules, "no ClusterRole rendered"
    assert _grant_violations(rules) == []


def test_readonly_role_covers_the_crd_groups_this_homelab_deploys():
    """`view` covers no CRD group except Flux's six, which `flux-view-flux-system` aggregates
    into it (`test_aggregated_clusterroles.py` pins them). Any other group missing from the
    list degrades silently: the kubeconfig still works, that one `kubectl get` says
    Forbidden, and the caller falls back to sudo."""
    groups = {g for rule in _readonly_rules() for g in rule.get("apiGroups", [])}
    # Read off the parsed apiVersion rather than the macro's text, where `traefik.io` also appears
    # in comments and annotation keys.
    traefik_groups = {
        doc["apiVersion"].split("/", 1)[0]
        for _role, _tpl, doc in rendered_docs()
        if doc["kind"] in {"IngressRoute", "Middleware"}
    }
    assert traefik_groups, "no IngressRoute or Middleware rendered — check the census"
    # Exact match, not `in`: see tests/repo/census_rows/test_census_rows_python.py (row `no-host-shaped-membership-literal`)
    unreadable = sorted(g for g in traefik_groups if not any(g == x for x in groups))
    assert unreadable == [], (
        f"IngressRoute/Middleware under {unreadable} unreadable without sudo"
    )
    # `upgrade.cattle.io` holds the system-upgrade-controller's Plans.
    assert any(g == "upgrade.cattle.io" for g in groups)
    # Both sides: the group is derived from the gate script's own resource argument.
    dotted = [a for a in etcd_restore.SNAPSHOT_FILES_ARGS if "." in a]
    assert dotted == ["etcdsnapshotfiles.k3s.cattle.io"], (
        "the etcd restore gate no longer reads one fully-qualified CRD — re-derive its group"
    )
    gate_group = dotted[0].split(".", 1)[1]
    assert any(g == gate_group for g in groups), (
        "ETCDSnapshotFile unreadable without sudo, so `runbook_gates.py etcd-restore` gate 3 "
        "cannot check the snapshot it is about to restore (#2243)"
    )
