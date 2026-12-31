"""The jobs sidecar's code, and the CronJob that looks up the home addresses."""

from lib.repo_paths import JOB_FILES, SCRIPTS
from renderer.builders import cron, rbac
from renderer.builders.payload import flat_key, key_items, role_scripts
from renderer.builders.role import Context, Manifest

# The scheduler, then each job it starts by path.
SIDECAR_SCRIPTS = (
    "crowdsec_jobs.py",
    "bouncer_prune.py",
    "home_allowlist.py",
    "home_ips_discover.py",
)
# What the `crowdsec-home-ips` CronJob runs, out of the `crowdsec-jobs` ConfigMap.
HOME_IPS = "files/home_ips_discover.py"


def _sidecar_code(ctx: Context) -> dict[str, str]:
    """Each file the sidecar mounts at /jobs: its scripts and what they import."""
    code: dict[str, str] = {}
    for script in SIDECAR_SCRIPTS:
        code |= role_scripts(ctx, f"files/{script}", roots=(JOB_FILES, SCRIPTS))
    return code


def sidecar_volume(ctx: Context) -> Manifest:
    """The sidecar's /jobs volume, which mounts each key of `crowdsec-jobs` at its path."""
    return {
        "name": "crowdsec-jobs-code",
        "configMap": {"name": "crowdsec-jobs", "items": key_items(_sidecar_code(ctx))},
    }


def jobs_configmap(ctx: Context) -> list[Manifest]:
    """The `crowdsec-jobs` ConfigMap: the scheduler and its jobs.

    Python puts the scheduler's own directory on sys.path, so the scripts sit flat at the
    mount, and a module of `scripts/` at its path there. The `crowdsec-home-ips` CronJob
    mounts `HOME_IPS` and what it imports out of this ConfigMap too.

    No secret goes in, and the sidecar takes none from a Secret. A change here
    changes the role's render, so the shared rollout restart restarts the whole engine pod,
    LAPI included. That restart is the cost of every job edit.
    """
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "crowdsec-jobs", "namespace": ctx["k8s_namespace"]},
            "data": {flat_key(p): text for p, text in _sidecar_code(ctx).items()},
        },
    ]


def home_ips_configmap(ctx: Context) -> Manifest:
    """The home addresses the `crowdsec-home-ips` CronJob looks up.

    The crowdsec-jobs sidecar mounts it, and its home allowlist reads the files
    (files/home_ips_discover.py, files/home_allowlist.py).
    """
    # DECIDED: rendered with no `data` keys, so each field has one writer: Flux owns none, and an
    # apply reverts nothing the CronJob wrote. The object must exist before the first run, because
    # RBAC cannot narrow `create` by name and the CronJob's Role names this one object.
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": ctx["crowdsec_k8s_home_ips_configmap"],
            "namespace": ctx["k8s_namespace"],
        },
    }


def home_ips_rbac(ctx: Context) -> list[Manifest]:
    """The CronJob's identity: `patch` on its one ConfigMap and nothing else.

    The job writes that ConfigMap with a JSON merge patch and makes no other API call
    (files/home_ips_discover.py), so it needs no `get`.
    tests/k8s/rbac/test_rbac_against_rest_script.py runs the module's main with a recording
    client and holds this Role to the calls it records.
    """
    namespace = ctx["k8s_namespace"]
    return [
        rbac.account("crowdsec-home-ips", namespace),
        *rbac.grant(
            "crowdsec-home-ips",
            [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "verbs": ["patch"],
                    "resourceNames": [ctx["crowdsec_k8s_home_ips_configmap"]],
                }
            ],
            ("crowdsec-home-ips", namespace),
            namespace=namespace,
        ),
    ]


def home_ips_cronjob(ctx: Context) -> Manifest:
    """The `crowdsec-home-ips` CronJob, which looks the home addresses up on daniel-box.

    It runs on the host network: the pod network is IPv4-only and the /64 is visible only
    in the host's namespace (`/proc/net/if_inet6`). The namespace's baseline pod-security
    label warns on apply; nothing refuses it. The pod leaves from the node's address,
    outside NetworkPolicy selection, so it needs no `netpol_from` grant.
    `ClusterFirstWithHostNet` keeps `kubernetes.default.svc` resolvable. Its code is the
    crowdsec-jobs ConfigMap; `items` mounts only the files this job runs.
    """
    period = ctx["crowdsec_k8s_home_ips_period_minutes"]
    pod = cron.script_pod(
        ctx,
        "crowdsec-home-ips",
        "/jobs/home_ips_discover.py",
        [
            {"name": "HOME_IPS_NAMESPACE", "value": ctx["k8s_namespace"]},
            {
                "name": "HOME_IPS_CONFIGMAP",
                "value": ctx["crowdsec_k8s_home_ips_configmap"],
            },
            {"name": "WAN_PROBE_URLS", "value": " ".join(ctx["wan_probe_urls"])},
        ],
        {"name": "crowdsec-jobs", "items": key_items(role_scripts(ctx, HOME_IPS))},
    )
    return cron.cron_job(
        "crowdsec-home-ips",
        ctx["k8s_namespace"],
        f"*/{period} * * * *",
        {
            **pod,
            "hostNetwork": True,
            "dnsPolicy": "ClusterFirstWithHostNet",
            "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
        },
        deadline=ctx["crowdsec_k8s_home_ips_deadline_seconds"],
        ttl=ctx["crowdsec_k8s_home_ips_job_ttl_seconds"],
        # A missed run is not made up, and a failed one is not retried: the next one looks
        # the addresses up again, and the sidecar pages a stale lookup.
        starting_deadline=period * 60,
        # Inert: nothing selects this label, and the host network is outside NetworkPolicy
        # selection anyway.
        labels={"netpol-baseline": "enforced"},
    )
