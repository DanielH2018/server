"""longhorn-seed's manifests: the hourly job, its code and its identity."""

from lib.repo_paths import JOB_FILES, SCRIPTS
from renderer.builders import rbac as rbac_shapes
from renderer.builders import cron
from renderer.builders.payload import flat_key, key_items, role_scripts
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


def _code(ctx: Context) -> dict[str, str]:
    """The script, the API client and the backup names."""
    return role_scripts(ctx, "files/longhorn_seed.py", roots=(JOB_FILES, SCRIPTS))


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx),
        "data": {flat_key(path): text for path, text in _code(ctx).items()},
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
    return cron.cron_job(
        NAME,
        ctx["k8s_longhorn_namespace"],
        ctx["longhorn_seed_k8s_schedule"],
        cron.script_pod(
            ctx,
            NAME,
            "/config/longhorn_seed.py",
            [],
            {"name": NAME, "items": key_items(_code(ctx))},
            cpu_limit="200m",
            mem_limit="128Mi",
        ),
        deadline=ctx["longhorn_seed_k8s_deadline_seconds"],
        ttl=ctx["longhorn_seed_k8s_job_ttl_seconds"],
        starting_deadline=ctx["longhorn_seed_k8s_starting_deadline_seconds"],
        suspend=ctx["longhorn_seed_k8s_suspend"],
    )


def rbac(ctx: Context) -> list[Manifest]:
    """The job's identity, whose rules are the calls `files/longhorn_seed.py` makes.

    The script lists five Longhorn kinds, creates a Snapshot and reads it back by name, and
    creates a Backup. `resourceNames` cannot narrow `list` or `create`.
    `tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py` holds the rules to the calls a recording
    client sees.
    """
    namespace = ctx["k8s_longhorn_namespace"]
    return [
        rbac_shapes.account(NAME, namespace),
        *rbac_shapes.grant(
            NAME,
            [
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
            (NAME, namespace),
            namespace=namespace,
        ),
    ]
