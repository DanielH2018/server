"""longhorn-reconcile's manifests: the hourly job, its inputs and its identity."""

import json

from lib.repo_paths import JOB_FILES, SCRIPTS
from renderer.builders import workload
from renderer.builders.payload import flat_key, key_items, role_scripts
from renderer.builders.role import Context, Manifest

NAME = "longhorn-reconcile"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "admission-policy.yaml": admission_policy(ctx),
        "configmap.yaml": [configmap(ctx)],
        "cronjob.yaml": [cronjob(ctx)],
        "rbac.yaml": rbac(ctx),
    }


def _metadata(ctx: Context) -> Manifest:
    return {"name": NAME, "namespace": ctx["k8s_longhorn_namespace"]}


def _code(ctx: Context) -> dict[str, str]:
    """The job's inputs: each claim's tier, the script and what it imports.

    `tiers.json` holds the three tier lists this role's defaults derive from `services`. The
    script reads `r2` for a Volume's `spec.backupTargetName`, and `weekly` and `nobackup`
    for the recurring-job group labels. No secret goes in here.
    """
    tiers = {
        "r2": ctx["k3s_longhorn_r2_volumes"],
        "weekly": ctx["k3s_longhorn_weekly_volumes"],
        "nobackup": ctx["k3s_longhorn_nobackup_volumes"],
    }
    roots = (JOB_FILES, SCRIPTS)
    return {
        "tiers.json": json.dumps(tiers, sort_keys=True),
        **role_scripts(ctx, "files/longhorn_reconcile.py", roots=roots),
    }


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx),
        "data": {flat_key(path): text for path, text in _code(ctx).items()},
    }


def cronjob(ctx: Context) -> Manifest:
    """The hourly job, which merge-patches a Volume CR's tier or snapshot limit and nothing else.

    `concurrencyPolicy: Forbid` keeps two scheduled runs off each other. The gate Job Flux
    copies from this jobTemplate (`flux_cronjob_gates`) has no ownerReference to the CronJob,
    so Forbid does not cover it. An overlapping run computes the same plan, so its patch
    finds the label set.

    The pod carries no `netpol-baseline` label: `longhorn-system` is outside the default-deny
    rollout. It opens no inbound connection and reaches only the API server.
    """
    uid = ctx["longhorn_reconcile_k8s_uid"]
    container = {
        "name": NAME,
        "image": ctx["k8s_python_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/config/longhorn_reconcile.py"],
        "env": [
            {"name": "RECONCILE_NAMESPACE", "value": ctx["k8s_longhorn_namespace"]},
            {"name": "RECONCILE_TIERS_FILE", "value": "/config/tiers.json"},
            {
                "name": "RECONCILE_SNAPSHOT_LIMIT_CLAIMS",
                "value": " ".join(ctx["longhorn_reconcile_k8s_snapshot_limit_claims"]),
            },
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
            {
                "name": "longhorn-reconcile-code",
                "mountPath": "/config",
                "readOnly": True,
            }
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["longhorn_reconcile_k8s_cpu_limit"],
            mem_limit=ctx["longhorn_reconcile_k8s_mem_limit"],
            cpu_request=ctx["longhorn_reconcile_k8s_cpu_request"],
            mem_request=ctx["longhorn_reconcile_k8s_mem_request"],
        ),
    }
    labels = {"labels": {"app": NAME}}
    return {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": _metadata(ctx),
        "spec": {
            "schedule": ctx["longhorn_reconcile_k8s_schedule"],
            "timeZone": "Etc/UTC",
            "concurrencyPolicy": "Forbid",
            "startingDeadlineSeconds": ctx[
                "longhorn_reconcile_k8s_starting_deadline_seconds"
            ],
            "successfulJobsHistoryLimit": 1,
            "failedJobsHistoryLimit": 2,
            "jobTemplate": {
                "metadata": labels,
                "spec": {
                    "activeDeadlineSeconds": ctx[
                        "longhorn_reconcile_k8s_deadline_seconds"
                    ],
                    "ttlSecondsAfterFinished": ctx[
                        "longhorn_reconcile_k8s_job_ttl_seconds"
                    ],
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
                                    "name": "longhorn-reconcile-code",
                                    "configMap": {
                                        "name": NAME,
                                        "items": key_items(_code(ctx)),
                                    },
                                }
                            ],
                        },
                    },
                },
            },
        },
    }


def rbac(ctx: Context) -> list[Manifest]:
    """The job's identity, whose rules are the calls `files/longhorn_reconcile.py` makes.

    The script lists every Volume CR in longhorn-system and merge-patches one. It never
    GETs a single Volume, so `get` is absent, and `resourceNames` cannot narrow `list`. It
    lists PersistentVolumeClaims cluster-wide to find the `longhorn`-class claims, hence a
    ClusterRole. `tests/k8s/rbac/test_rbac_against_rest_script.py` holds the rules to the
    calls a recording client sees.
    """
    api = "rbac.authorization.k8s.io"
    subjects = [
        {
            "kind": "ServiceAccount",
            "name": NAME,
            "namespace": ctx["k8s_longhorn_namespace"],
        }
    ]
    return [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _metadata(ctx)},
        {
            "apiVersion": f"{api}/v1",
            "kind": "Role",
            "metadata": _metadata(ctx),
            "rules": [
                {
                    "apiGroups": ["longhorn.io"],
                    "resources": ["volumes"],
                    "verbs": ["list", "patch"],
                }
            ],
        },
        {
            "apiVersion": f"{api}/v1",
            "kind": "RoleBinding",
            "metadata": _metadata(ctx),
            "roleRef": {"apiGroup": api, "kind": "Role", "name": NAME},
            "subjects": subjects,
        },
        {
            "apiVersion": f"{api}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": NAME},
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["persistentvolumeclaims"],
                    "verbs": ["list"],
                }
            ],
        },
        {
            "apiVersion": f"{api}/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": NAME},
            "roleRef": {"apiGroup": api, "kind": "ClusterRole", "name": NAME},
            "subjects": subjects,
        },
    ]


def admission_policy(ctx: Context) -> list[Manifest]:
    """Keeps a Longhorn Volume's owners out of reach of the job that may patch it.

    An owner decides when Kubernetes deletes an object, and the job holds no `delete`. Longhorn
    generates Volume names, so RBAC cannot narrow the grant by name.

    The policy names no other field. Longhorn's own webhook fills empty `spec` fields on every
    update, so a rule that lists the fields a job may change would refuse the job after an
    upgrade adds one.
    """
    accounts = [f"system:serviceaccount:{ctx['k8s_longhorn_namespace']}:{NAME}"]
    name = "longhorn-volume-owners"
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": name},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["longhorn.io"],
                        "apiVersions": ["v1beta2"],
                        "resources": ["volumes"],
                        "operations": ["UPDATE"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "volume-patching-jobs",
                    "expression": f"request.userInfo.username in {accounts}",
                }
            ],
            "validations": [
                {
                    "expression": "!has(object.metadata.ownerReferences) || "
                    "(has(oldObject.metadata.ownerReferences) && "
                    "object.metadata.ownerReferences == oldObject.metadata.ownerReferences)",
                    "message": "this job may not give a Longhorn Volume an owner",
                }
            ],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": name},
        "spec": {"policyName": name, "validationActions": ["Deny"]},
    }
    return [policy, binding]
