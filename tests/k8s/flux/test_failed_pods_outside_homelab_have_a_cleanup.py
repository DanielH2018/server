"""A Failed pod the weekly reboot leaves in an add-on namespace has something that deletes it.

`homelab` has two cleanups: `ttlSecondsAfterFinished` on every in-window CronJob
(`test_reboot_window_cronjobs_age_out.py`) and the `failed-pod-reaper` CronJob, whose Role
grants only in `homelab`. The add-on namespaces run Jobs this repo does not render, so neither
reaches them: k3s's helm-install Jobs in `kube-system` and Longhorn's backup Jobs in
`longhorn-system`. A pod the reboot fails there stays Failed, because the
controller-manager's `terminated-pod-gc-threshold` is 12500 pods.

Covered means the render holds a CronJob whose ServiceAccount may `list` and `delete` pods in
that namespace, through a Role, or through a ClusterRole bound there or cluster-wide. A grant no
CronJob runs as deletes nothing, so it does not count.

`system-upgrade` is left out of the Job check on purpose: the vendored controller's
`default-controller-env` sets `SYSTEM_UPGRADE_JOB_TTL_SECONDS_AFTER_FINISH` to 900, and no
patch overrides it, so a SUC Plan Job ages out on its own.

Kubelet's graceful node shutdown fails every ReplicaSet pod a reboot stops, in every
namespace, and the ReplicaSet replaces it beside the Failed one. So every namespace that runs
a ReplicaSet needs a reaper CronJob that names it in `REAPER_NAMESPACES` or
`REAPER_JOB_NAMESPACES` and may list and delete pods there.

Run: uv run pytest tests/k8s/flux/test_failed_pods_outside_homelab_have_a_cleanup.py
"""

import copy

import pytest
from _k8s_render import rendered_docs

# The add-on namespaces whose Job pods no rendered TTL or grant reaches.
UNREAPED_NAMESPACES = ("kube-system", "longhorn-system")

# Namespaces whose Deployments come from a vendored add-on, so the render holds none.
VENDORED_DEPLOYMENT_NAMESPACES = frozenset(
    {"longhorn-system", "metallb-system", "system-upgrade"}
)


def _admits(values, wanted: str) -> bool:
    values = values or []
    return wanted in values or "*" in values


def _deletes_pods(rules) -> bool:
    """Whether one rule in `rules` grants both `list` and `delete` on core pods."""
    return any(
        _admits(rule.get("apiGroups"), "")
        and _admits(rule.get("resources"), "pods")
        and _admits(rule.get("verbs"), "list")
        and _admits(rule.get("verbs"), "delete")
        for rule in rules or []
    )


def reaper_accounts(docs: list[dict], namespace: str) -> set[tuple[str, str]]:
    """The (namespace, name) ServiceAccounts that may list and delete pods in `namespace`."""
    roles = {
        (doc["kind"], doc["metadata"].get("namespace"), doc["metadata"]["name"])
        for doc in docs
        if doc.get("kind") in ("Role", "ClusterRole")
        and _deletes_pods(doc.get("rules"))
    }
    accounts = set()
    for doc in docs:
        kind = doc.get("kind")
        if kind not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        bound_in = doc["metadata"].get("namespace")
        if kind == "RoleBinding" and bound_in != namespace:
            continue
        ref = doc.get("roleRef") or {}
        ref_ns = bound_in if ref.get("kind") == "Role" else None
        if (ref.get("kind"), ref_ns, ref.get("name")) not in roles:
            continue
        for subject in doc.get("subjects") or []:
            if subject.get("kind") == "ServiceAccount":
                accounts.add((subject.get("namespace") or bound_in, subject["name"]))
    return accounts


def cronjob_accounts(docs: list[dict]) -> set[tuple[str, str]]:
    """The (namespace, ServiceAccount) every rendered CronJob's pods run as."""
    found = set()
    for doc in docs:
        if doc.get("kind") != "CronJob":
            continue
        pod = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        found.add(
            (doc["metadata"].get("namespace"), pod.get("serviceAccountName", "default"))
        )
    return found


@pytest.mark.parametrize("namespace", UNREAPED_NAMESPACES)
def test_a_cronjob_may_delete_the_failed_pods_in_the_namespace(namespace: str) -> None:
    docs = [doc for _, _, doc in rendered_docs()]
    runners = reaper_accounts(docs, namespace) & cronjob_accounts(docs)
    assert runners, (
        f"no rendered CronJob runs as a ServiceAccount that may list and delete pods in "
        f"{namespace}, so a Job pod the reboot fails there stays Failed (#6460)"
    )


def _reaped_namespaces(docs: list[dict]) -> set[str]:
    """The namespaces a reaper CronJob deletes tombstones in, under a grant that allows it."""
    reaped = set()
    for doc in docs:
        if doc.get("kind") != "CronJob":
            continue
        pod = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        account = (doc["metadata"].get("namespace"), pod.get("serviceAccountName"))
        for container in pod["containers"]:
            env = {e["name"]: e.get("value", "") for e in container.get("env") or []}
            named = (
                env.get("REAPER_NAMESPACES", "")
                + " "
                + env.get("REAPER_JOB_NAMESPACES", "")
            ).split()
            reaped |= {ns for ns in named if account in reaper_accounts(docs, ns)}
    return reaped


def replicaset_namespaces(docs: list[dict]) -> set[str]:
    """The namespaces that run a Deployment: the render's, and the vendored add-ons'."""
    rendered = {
        doc["metadata"].get("namespace")
        for doc in docs
        if doc.get("kind") == "Deployment"
    }
    return rendered | VENDORED_DEPLOYMENT_NAMESPACES


def test_every_namespace_that_runs_a_replicaset_has_a_tombstone_reaper() -> None:
    # fact: k8s/roles/failed-pod-reaper/CLAUDE.md#Notable
    docs = [doc for _, _, doc in rendered_docs()]
    wanted = replicaset_namespaces(docs)
    assert {"homelab", "observability", "flux-system"} <= wanted
    assert sorted(wanted - _reaped_namespaces(docs)) == [], (
        "no reaper CronJob names these namespaces with a grant there, so the ReplicaSet "
        "pods the weekly reboot's graceful shutdown fails stay Failed"
    )


def test_a_namespace_missing_from_the_reaper_lists_is_flagged() -> None:
    docs = copy.deepcopy([doc for _, _, doc in rendered_docs()])
    for doc in docs:
        if doc.get("kind") == "CronJob":
            pod = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
            for container in pod["containers"]:
                for e in container.get("env") or []:
                    if e["name"] == "REAPER_NAMESPACES":
                        e["value"] = e["value"].replace("observability", "")
    assert "observability" not in _reaped_namespaces(docs)
