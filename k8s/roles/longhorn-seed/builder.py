"""longhorn-seed's manifests: the hourly job, its code and its identity."""

from pathlib import Path

from lib.role_files import repo_file_path
from renderer.builders import workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest

NAME = "longhorn-seed"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "cronjob.yaml": [cronjob(ctx)],
        "rbac.yaml": rbac(ctx),
    }


def _metadata(ctx: Context) -> Manifest:
    return {"name": NAME, "namespace": ctx["k8s_longhorn_namespace"]}


def _repo_file(ctx: Context, path: str) -> str:
    return repo_file_path(Path(ctx["role_path"]), path).read_text().rstrip() + "\n"


def configmap(ctx: Context) -> Manifest:
    """The job's code: the script, the CRs it shares with the operator's seed, and the connector."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx),
        "data": {
            "longhorn_seed.py": role_file(ctx, "files/longhorn_seed.py") + "\n",
            "seed_backup.py": _repo_file(
                ctx, "scripts/renderer/job_files/seed_backup.py"
            ),
            "flux_job_connect.py": _repo_file(
                ctx, "scripts/renderer/job_files/flux_job_connect.py"
            ),
        },
    }


def cronjob(ctx: Context) -> Manifest:
    """The hourly job, which creates a seed's Snapshot and Backup and nothing else.

    `concurrencyPolicy: Forbid` keeps two scheduled runs off each other. The gate Job Flux
    copies from this jobTemplate (`flux_cronjob_gates`) has no ownerReference to the CronJob,
    so Forbid does not cover it. An overlapping run picks the same volume under the same seed
    name, and its creates answer 409, which the script takes as created.

    The pod carries no `netpol-baseline` label: `longhorn-system` is outside the default-deny
    rollout. It opens no inbound connection and reaches only the API server.
    """
    uid = ctx["longhorn_seed_k8s_uid"]
    container = {
        "name": NAME,
        "image": ctx["longhorn_seed_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/config/longhorn_seed.py"],
        "env": [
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
            {"name": "longhorn-seed-code", "mountPath": "/config", "readOnly": True}
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["longhorn_seed_k8s_cpu_limit"],
            mem_limit=ctx["longhorn_seed_k8s_mem_limit"],
            cpu_request=ctx["longhorn_seed_k8s_cpu_request"],
            mem_request=ctx["longhorn_seed_k8s_mem_request"],
        ),
    }
    labels = {"labels": {"app": NAME}}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": _metadata(ctx),
        "spec": {
            "schedule": ctx["longhorn_seed_k8s_schedule"],
            "timeZone": "Etc/UTC",
            "suspend": ctx["longhorn_seed_k8s_suspend"],
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": ctx[
                "longhorn_seed_k8s_starting_deadline_seconds"
            ],
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "metadata": labels,
                "spec": {
                    "activeDeadlineSeconds": ctx["longhorn_seed_k8s_deadline_seconds"],
                    "ttlSecondsAfterFinished": ctx["longhorn_seed_k8s_job_ttl_seconds"],
                    # No retry: the next run is an hour away and reads the same state.
                    "backoffLimit": 0,
                    "template": {
                        "metadata": labels,
                        # Its ServiceAccount holds the job's verbs and no others, so the
                        # pod mounts its token.
                        "spec": {
                            "restartPolicy": "Never",
                            "enableServiceLinks": False,
                            "serviceAccountName": NAME,
                            "automountServiceAccountToken": True,
                            "priorityClassName": "homelab-best-effort",
                            "securityContext": {
                                "runAsNonRoot": True,
                                "runAsUser": uid,
                                "runAsGroup": uid,
                                "seccompProfile": {"type": "RuntimeDefault"},
                            },
                            "containers": [container],
                            "volumes": [
                                {
                                    "name": "longhorn-seed-code",
                                    "configMap": {"name": NAME},
                                }
                            ],
                        },
                    },
                },
            },
        },
    }


def rbac(ctx: Context) -> list[Manifest]:
    """The job's identity, whose rules are the calls `files/longhorn_seed.py` makes.

    The script lists five Longhorn kinds, creates a Snapshot and reads it back by name, and
    creates a Backup. `resourceNames` cannot narrow `list` or `create`.
    `tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py` holds the rules to the calls a recording
    client sees.
    """
    api = "rbac.authorization.k8s.io"
    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _metadata(ctx)},
        {
            "apiVersion": f"{api}/v1",
            "kind": "Role",
            "metadata": _metadata(ctx),
            "rules": [
                {
                    "apiGroups": ["longhorn.io"],
                    "resources": ["volumes", "backuptargets", "recurringjobs"],
                    "verbs": ["list"],
                },
                {
                    "apiGroups": ["longhorn.io"],
                    "resources": ["backups"],
                    "verbs": ["list", "create"],
                },
                {
                    "apiGroups": ["longhorn.io"],
                    "resources": ["snapshots"],
                    "verbs": ["list", "get", "create"],
                },
            ],
        },
        {
            "apiVersion": f"{api}/v1",
            "kind": "RoleBinding",
            "metadata": _metadata(ctx),
            "roleRef": {"apiGroup": api, "kind": "Role", "name": NAME},
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": NAME,
                    "namespace": ctx["k8s_longhorn_namespace"],
                }
            ],
        },
    ]
