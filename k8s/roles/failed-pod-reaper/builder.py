"""failed-pod-reaper's manifests: two CronJobs that run one script, and their identities.

`files/failed_pod_reaper.py` holds both rules and what they leave alone.

`failed-pod-reaper`, in the workload namespace, deletes the ReplicaSet pods the kubelet
stopped at a node shutdown or rejected at admission because dri-device-plugin had not
re-registered `devic.es/dri` yet. It runs there because those pods are there, and a Role
grants only in its own namespace. The namespace baseline fences ingress only, and the job
takes no connection, so it needs no `netpol_from` grant.

`failed-pod-reaper-addons`, in kube-system, deletes the same tombstones in every namespace
`failed_pod_reaper_job_namespaces` and `failed_pod_reaper_tombstone_namespaces` name, and the
Failed Job pods in the first.
"""

from renderer.builders import cron, rbac
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest

NAME = "failed-pod-reaper"
# No baseline selects kube-system, so the add-on pod carries no netpol label.
# DECIDED: the add-on sweep runs as its own ServiceAccount in kube-system, not as the
# workload namespace's reaper, because only a principal that can already create pods in kube-system
# can run a pod as this account.
ADDONS = "failed-pod-reaper-addons"
ADDONS_NAMESPACE = "kube-system"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    namespace = ctx["k8s_namespace"]
    job_namespaces = ctx["failed_pod_reaper_job_namespaces"]
    tombstone_namespaces = ctx["failed_pod_reaper_tombstone_namespaces"]
    return {
        "cronjob.yaml": [
            *reaper(
                ctx,
                NAME,
                namespace,
                {"REAPER_NAMESPACES": namespace},
                {"netpol-baseline": "enforced"},
            ),
            *reaper(
                ctx,
                ADDONS,
                ADDONS_NAMESPACE,
                {
                    "REAPER_JOB_NAMESPACES": " ".join(job_namespaces),
                    "REAPER_NAMESPACES": " ".join(tombstone_namespaces),
                },
                {},
            ),
        ],
        "rbac.yaml": [
            rbac.account(NAME, namespace),
            *_grant(NAME, namespace, namespace),
            rbac.account(ADDONS, ADDONS_NAMESPACE),
            *(
                doc
                for reaped in [*job_namespaces, *tombstone_namespaces]
                for doc in _grant(ADDONS, reaped, ADDONS_NAMESPACE)
            ),
        ],
    }


def reaper(
    ctx: Context, name: str, namespace: str, env: dict[str, str], labels: dict[str, str]
) -> list[Manifest]:
    """The ConfigMap that carries the script and the API client, then the CronJob `name` that runs it.

    Args:
        ctx: The role's render context.
        name: The CronJob's name, and its ConfigMap's, ServiceAccount's and `app` label.
        namespace: The namespace the CronJob runs in.
        env: The namespaces the run reaps, as the script's `REAPER_*` variables.
        labels: The pod's labels beside `app`.
    """
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": namespace},
            "data": role_scripts(ctx, "files/failed_pod_reaper.py"),
        },
        cron.cron_job(
            name,
            namespace,
            ctx["failed_pod_reaper_schedule"],
            cron.script_pod(
                ctx,
                name,
                "/jobs/failed_pod_reaper.py",
                [{"name": key, "value": env[key]} for key in sorted(env)],
                {"name": name},
            ),
            deadline=ctx["failed_pod_reaper_deadline_seconds"],
            ttl=ctx["failed_pod_reaper_job_ttl_seconds"],
            # A missed run is not made up: the next one lists the Failed pods again.
            starting_deadline=300,
            labels=labels,
        ),
    ]


def _grant(name: str, namespace: str, account_namespace: str) -> list[Manifest]:
    """The Role that lets the account `name` reap `namespace`, then its binding.

    Each job makes two calls per namespace: it lists the Failed pods by field selector, and
    deletes each tombstone and each Failed Job pod of an add-on namespace. The grant cannot
    name pods: a tombstone's name is not known in advance, and RBAC has no field selector,
    so `delete` reaches every pod in the namespace. The script narrows it, and each delete
    carries a `uid` precondition. No `get`: the list returns every field the script reads.
    `tests/k8s/rbac/test_rbac_against_rest_script.py` holds the Role to the calls the
    script makes.
    """
    return rbac.grant(
        name,
        [{"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "delete"]}],
        (name, account_namespace),
        namespace=namespace,
    )
