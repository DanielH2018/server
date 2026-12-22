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

from renderer.builders import workload
from renderer.builders.payload import repo_file, role_file
from renderer.builders.role import Context, Manifest

NAME = "failed-pod-reaper"
# DECIDED: the add-on sweep runs as its own ServiceAccount in kube-system, not as the
# workload namespace's reaper. Its grant reaches every pod in the namespaces both lists
# name, and RBAC cannot narrow a delete by phase or owner. Only a principal that
# can already create pods in kube-system can run a pod as this account, so the grant adds no
# path from the workload namespace into the others. No baseline selects kube-system, so its
# pod carries no netpol label.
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
            _account(NAME, namespace),
            *_grant(NAME, namespace, namespace),
            _account(ADDONS, ADDONS_NAMESPACE),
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
    container = {
        "name": name,
        "image": ctx["failed_pod_reaper_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/jobs/failed_pod_reaper.py"],
        "env": [
            *({"name": key, "value": env[key]} for key in sorted(env)),
            # The API server's CA, which the automounted token volume carries.
            {
                "name": "SSL_CERT_FILE",
                "value": "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt",
            },
            # The ConfigMap mount is read-only, so Python cannot write __pycache__ there.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": f"{name}-code", "mountPath": "/jobs", "readOnly": True}
        ],
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="64Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    pod = {
        "restartPolicy": "Never",
        "enableServiceLinks": False,
        "serviceAccountName": name,
        "automountServiceAccountToken": True,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 65534,
            "runAsGroup": 65534,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "priorityClassName": "homelab-best-effort",
        "containers": [container],
        "volumes": [{"name": f"{name}-code", "configMap": {"name": name}}],
    }
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": namespace},
            "data": {
                "failed_pod_reaper.py": role_file(ctx, "files/failed_pod_reaper.py")
                + "\n",
                "flux_job_connect.py": repo_file(
                    ctx, "scripts/renderer/job_files/flux_job_connect.py"
                )
                + "\n",
                "flux_job_kube.py": repo_file(
                    ctx, "scripts/renderer/job_files/flux_job_kube.py"
                )
                + "\n",
            },
        },
        {
            "apiVersion": "batch/v1",
            "kind": "CronJob",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {
                "schedule": ctx["failed_pod_reaper_schedule"],
                "timeZone": "Etc/UTC",
                "concurrencyPolicy": "Forbid",
                # A missed run is not made up: the next one lists the Failed pods again.
                "startingDeadlineSeconds": 300,
                "successfulJobsHistoryLimit": 1,
                "failedJobsHistoryLimit": 2,
                "jobTemplate": {
                    "metadata": {"labels": {"app": name}},
                    "spec": {
                        "activeDeadlineSeconds": ctx[
                            "failed_pod_reaper_deadline_seconds"
                        ],
                        # No retry: the next run is one period away.
                        "backoffLimit": 0,
                        "ttlSecondsAfterFinished": ctx[
                            "failed_pod_reaper_job_ttl_seconds"
                        ],
                        "template": {
                            "metadata": {"labels": {"app": name, **labels}},
                            "spec": pod,
                        },
                    },
                },
            },
        },
    ]


def _account(name: str, namespace: str) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": namespace},
    }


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
    return [
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {"name": name, "namespace": namespace},
            "rules": [
                {"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "delete"]}
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": {"name": name, "namespace": namespace},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": name,
            },
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": name,
                    "namespace": account_namespace,
                }
            ],
        },
    ]
