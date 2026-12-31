"""longhorn-reconcile's manifests: the hourly job, its inputs and its identity."""

import json

from lib.repo_paths import JOB_FILES, SCRIPTS
from renderer.builders import rbac as rbac_shapes
from renderer.builders import cron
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
    """The hourly job, which merge-patches a Volume CR's tier and nothing else.

    `concurrencyPolicy: Forbid` keeps two scheduled runs off each other. The gate Job Flux
    copies from this jobTemplate (`flux_cronjob_gates`) has no ownerReference to the CronJob,
    so Forbid does not cover it. An overlapping run computes the same plan, so its patch
    finds the label set.

    The pod carries no `netpol-baseline` label: `longhorn-system` is outside the default-deny
    rollout. It opens no inbound connection and reaches only the API server.
    """
    return cron.cron_job(
        NAME,
        ctx["k8s_longhorn_namespace"],
        ctx["longhorn_reconcile_k8s_schedule"],
        cron.script_pod(
            ctx,
            NAME,
            "/config/longhorn_reconcile.py",
            [
                {"name": "RECONCILE_NAMESPACE", "value": ctx["k8s_longhorn_namespace"]},
                {"name": "RECONCILE_TIERS_FILE", "value": "/config/tiers.json"},
            ],
            {"name": NAME, "items": key_items(_code(ctx))},
            cpu_limit="200m",
            mem_limit="128Mi",
        ),
        deadline=ctx["longhorn_reconcile_k8s_deadline_seconds"],
        ttl=ctx["longhorn_reconcile_k8s_job_ttl_seconds"],
        starting_deadline=ctx["longhorn_reconcile_k8s_starting_deadline_seconds"],
    )


def rbac(ctx: Context) -> list[Manifest]:
    """The job's identity, whose rules are the calls `files/longhorn_reconcile.py` makes.

    The script lists every Volume CR in longhorn-system and merge-patches one. It never
    GETs a single Volume, so `get` is absent, and `resourceNames` cannot narrow `list`. It
    lists PersistentVolumeClaims cluster-wide to find the `longhorn`-class claims, hence a
    ClusterRole. `tests/k8s/rbac/test_rbac_against_rest_script.py` holds the rules to the
    calls a recording client sees.
    """
    namespace = ctx["k8s_longhorn_namespace"]
    holder = (NAME, namespace)
    return [
        rbac_shapes.account(NAME, namespace),
        *rbac_shapes.grant(
            NAME,
            [
                {
                    "apiGroups": ["longhorn.io"],
                    "resources": ["volumes"],
                    "verbs": ["list", "patch"],
                }
            ],
            holder,
            namespace=namespace,
        ),
        *rbac_shapes.grant(
            NAME,
            [
                {
                    "apiGroups": [""],
                    "resources": ["persistentvolumeclaims"],
                    "verbs": ["list"],
                }
            ],
            holder,
        ),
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
