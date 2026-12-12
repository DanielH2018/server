"""The LAPI pod: the engine, its init containers, the jobs sidecar and the Service."""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port
from renderer.template_filters.service_tier import tier_priority_class

SEED_RESOURCES = workload.container_resources(
    cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
)
TOOL_RESOURCES = workload.container_resources(
    cpu_limit="100m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
)
NOBODY = workload.hardened_security_context(
    non_root=True, run_as_user=65534, run_as_group=65534
)

LAPI_REGISTER = """\
set -e
cs() { cscli -c /staging/etc/crowdsec/config.yaml "$@"; }
for machine in %s; do
  if ! cs machines list -o raw | grep -q "^$machine,"; then
    cs machines add "$machine" --password "$AGENT_PASSWORD" -f /dev/null
  fi
done
allowlist() {
  if ! out=$(cs allowlists create "$1" --description "$2" 2>&1); then
    case "$out" in
      *"already exist"*) ;;
      *) echo "$out" >&2; exit 1 ;;
    esac
  fi
}
allowlist home-ips 'Home IPs'
allowlist remote-ips 'Authenticated remote exits, TTL-managed by remote_allowlist.py'
"""

CONFIG_INSTALL = (
    "install -m 644 /seed/acquis.yaml /seed/profiles.yaml /seed/config.yaml.local"
    " /etc/crowdsec/"
    " && install -d /etc/crowdsec/parsers/s02-enrich /etc/crowdsec/notifications"
    " && install -m 644 /seed/whitelist.yaml /seed/trusted-remote-whitelist.yaml"
    " /etc/crowdsec/parsers/s02-enrich/"
    " && install -m 600 /seed/discord.yaml /etc/crowdsec/notifications/"
)


def deployment(ctx: Context) -> Manifest:
    """The `crowdsec` Deployment: the LAPI, AppSec and the in-pod jobs sidecar.

    It rolls under Recreate: the DB volume is ReadWriteOnce, and the old engine must
    release it before a new one opens the SQLite file.
    """
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "crowdsec", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "crowdsec"}},
            "template": {
                "metadata": {
                    "labels": {"app": "crowdsec", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Pinned to the node announcing the VIPs; the DECIDED marker in
                    # home-assistant's builder.py has why.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    # The token is not automounted: the crowdsec-jobs-token volume
                    # projects it into the sidecar alone, so the engine holds no
                    # Kubernetes credential. The volume sits off the default path
                    # (row no-mount-shadows-the-serviceaccount-token).
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], "crowdsec"),
                        service_account="crowdsec-jobs",
                        automount=False,
                    ),
                    "initContainers": init_containers(ctx),
                    "containers": [engine(ctx), jobs_sidecar(ctx)],
                    "volumes": volumes(ctx),
                },
            },
        },
    }


def init_containers(ctx: Context) -> list[Manifest]:
    image = ctx["crowdsec_k8s_image"]
    machines = [
        *ctx["crowdsec_k8s_sidecar_agents"].values(),
        *ctx["crowdsec_k8s_node_agent_machines"],
        "crowdsec-verify",
    ]
    return [
        {
            # The entrypoint overwrites /etc/crowdsec with defaults; seeding first makes
            # it treat ours as existing config.
            "name": "config-install",
            "image": image,
            "imagePullPolicy": "IfNotPresent",
            "command": ["/bin/sh", "-c", CONFIG_INSTALL],
            "securityContext": workload.hardened_security_context(),
            "volumeMounts": [
                {"name": "crowdsec-seed", "mountPath": "/seed", "readOnly": True},
                {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
            ],
            "resources": SEED_RESOURCES,
        },
        lapi_register(ctx, machines),
        {
            # cscli comes from the engine's own image so the jobs run the same version;
            # it is statically linked, so it runs in the python image.
            "name": "jobs-cscli",
            "image": image,
            "imagePullPolicy": "IfNotPresent",
            "command": ["cp", "/usr/local/bin/cscli", "/tools/cscli"],
            # nobody: the emptyDir is world-writable and the copy keeps 0755, so the
            # root sidecar runs it as `other`.
            "securityContext": NOBODY,
            "volumeMounts": [{"name": "crowdsec-jobs-tools", "mountPath": "/tools"}],
            "resources": TOOL_RESOURCES,
        },
        {
            "name": "jobs-kubectl",
            "image": ctx["crowdsec_k8s_jobs_kubectl_image"],
            "imagePullPolicy": "IfNotPresent",
            "command": ["cp", "/usr/bin/kubectl", "/tools/kubectl"],
            "securityContext": NOBODY,
            "volumeMounts": [{"name": "crowdsec-jobs-tools", "mountPath": "/tools"}],
            "resources": TOOL_RESOURCES,
        },
    ]


def lapi_register(ctx: Context, machines: list[str]) -> Manifest:
    """The init container that registers every agent machine and the two allowlists.

    It runs before the LAPI serves; the entrypoint registers only its own agent. cscli
    writes the SQLite file directly and needs no LAPI, and the config is the image's
    staging copy because the entrypoint writes config.yaml only after init containers run.
    A re-run adds nothing (no `--force`), so a rotated password needs the registrations
    deleted first (docs/deploy/secret-rotation.md). An existing allowlist is the one
    tolerated failure; any other exits non-zero and holds the pod. The password reaches
    `cscli` in argv, readable by node root in `ps`; the entrypoint does the same.
    """
    return {
        "name": "lapi-register",
        "image": ctx["crowdsec_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", LAPI_REGISTER % " ".join(machines)],
        "env": [
            workload.secret_env("AGENT_PASSWORD", "crowdsec-env", "AGENT_PASSWORD")
        ],
        # Root with every capability dropped: crowdsec-db and its SQLite file belong to
        # root, so the owner's write bit is enough.
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec", "readOnly": True},
            {"name": "crowdsec-db", "mountPath": "/var/lib/crowdsec/data"},
            {"name": "crowdsec-tmp", "mountPath": "/tmp"},
        ],
        "resources": SEED_RESOURCES,
    }


def engine(ctx: Context) -> Manifest:
    """The `crowdsec` container.

    Readiness is `cscli lapi status`, which round-trips the LAPI with real credentials, so
    ready means the WAF and ban chain can answer. cscli reads credentials from files, so
    none appear in the probe spec.
    """
    status = {"exec": {"command": ["cscli", "lapi", "status"]}}
    return {
        "name": "crowdsec",
        "image": ctx["crowdsec_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"name": "lapi", "containerPort": ctx["crowdsec_k8s_lapi_port"]},
            {"name": "appsec", "containerPort": ctx["crowdsec_k8s_appsec_port"]},
            {
                "name": "metrics",
                "containerPort": metrics_port(ctx["services"], "crowdsec"),
            },
        ],
        "env": [
            {"name": "TZ", "value": str(ctx["tz"])},
            {"name": "COLLECTIONS", "value": str(ctx["crowdsec_k8s_collections"])},
        ],
        "envFrom": [{"secretRef": {"name": "crowdsec-env"}}],
        # Root: the LAPI plugin broker forks the notification plugin and drops it to
        # 'nobody' (SETUID/SETGID); CHOWN+DAC_OVERRIDE cover first-touch ownership of the
        # PVC-backed DB dir.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "DAC_OVERRIDE", "SETUID", "SETGID"]
        ),
        "volumeMounts": [
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
            {"name": "crowdsec-db", "mountPath": "/var/lib/crowdsec/data"},
            {"name": "crowdsec-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            **status,
            "initialDelaySeconds": 15,
            "periodSeconds": 15,
            "timeoutSeconds": 10,
        },
        "livenessProbe": {
            **status,
            "initialDelaySeconds": 60,
            "periodSeconds": 60,
            "timeoutSeconds": 10,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["crowdsec_k8s_cpu_limit"],
            mem_limit=ctx["crowdsec_k8s_mem_limit"],
            cpu_request=ctx["crowdsec_k8s_cpu_request"],
            mem_request=ctx["crowdsec_k8s_mem_request"],
        ),
    }


def jobs_sidecar(ctx: Context) -> Manifest:
    """The `crowdsec-jobs` container, which runs the maintenance jobs beside the LAPI.

    It shares the engine's config and database volumes, so cscli reaches the LAPI's
    database with no `pods/exec` grant. It is root with every capability dropped (the SQLite
    file belongs to root), and /etc/crowdsec is read-only so a job cannot change the
    engine's config. It has no probe: a crash takes the pod out of Ready and the LAPI out
    of its Service, so the scheduler never exits on a job failure.
    """
    jobs_port = metrics_port(ctx["services"], "crowdsec-jobs")
    return {
        "name": "crowdsec-jobs",
        "image": ctx["crowdsec_k8s_jobs_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/jobs/crowdsec_jobs.py"],
        "ports": [{"name": "jobs-metrics", "containerPort": jobs_port}],
        "env": [
            # kubectl's discovery cache goes under $HOME.
            {"name": "HOME", "value": "/tmp"},
            # The ConfigMap mount is read-only, so Python cannot write __pycache__ there.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            # A pipe is block-buffered and an OOM kill discards the buffer, so each
            # verdict line must be unbuffered.
            {"name": "PYTHONUNBUFFERED", "value": "1"},
            {"name": "KUBECONFIG", "value": "/jobs/kubeconfig"},
            {"name": "JOBS_METRICS_PORT", "value": str(jobs_port)},
            {
                "name": "HOME_IPS_CONFIGMAP",
                "value": str(ctx["crowdsec_k8s_home_ips_configmap"]),
            },
            {
                "name": "HOME_IPS_STALE_AFTER_S",
                "value": str(ctx["crowdsec_k8s_home_ips_stale_after_seconds"]),
            },
        ],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec", "readOnly": True},
            {"name": "crowdsec-db", "mountPath": "/var/lib/crowdsec/data"},
            {"name": "crowdsec-jobs-code", "mountPath": "/jobs", "readOnly": True},
            {"name": "crowdsec-jobs-tools", "mountPath": "/tools", "readOnly": True},
            {
                "name": "crowdsec-jobs-token",
                "mountPath": "/var/run/crowdsec-jobs",
                "readOnly": True,
            },
            {"name": "crowdsec-jobs-tmp", "mountPath": "/tmp"},
            # The entrypoint links /staging/var/lib/crowdsec/data entries into
            # crowdsec-db, `trace` among them; this image has no /staging, so without the
            # mount every cscli call fails (`mkdir .../trace: file exists`).
            {
                "name": "crowdsec-jobs-trace",
                "mountPath": "/staging/var/lib/crowdsec/data/trace",
            },
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["crowdsec_k8s_jobs_cpu_limit"],
            mem_limit=ctx["crowdsec_k8s_jobs_mem_limit"],
            cpu_request=ctx["crowdsec_k8s_jobs_cpu_request"],
            mem_request=ctx["crowdsec_k8s_jobs_mem_request"],
        ),
    }


def volumes(ctx: Context) -> list[Manifest]:
    return [
        {"name": "crowdsec-seed", "secret": {"secretName": "crowdsec-config"}},
        {"name": "crowdsec-etc", "emptyDir": {}},
        {
            "name": "crowdsec-db",
            "persistentVolumeClaim": {"claimName": ctx["crowdsec_k8s_claim"]},
        },
        {"name": "crowdsec-tmp", "emptyDir": {}},
        {
            "name": "crowdsec-jobs-code",
            "projected": {
                "sources": [
                    {"configMap": {"name": "crowdsec-jobs"}},
                    {
                        "configMap": {
                            "name": "crowdsec-jobs-lib",
                            "items": [
                                {
                                    "key": "check_exporter.py",
                                    "path": "lib/check_exporter.py",
                                }
                            ],
                        }
                    },
                ]
            },
        },
        {"name": "crowdsec-jobs-tools", "emptyDir": {}},
        {"name": "crowdsec-jobs-tmp", "emptyDir": {}},
        {"name": "crowdsec-jobs-trace", "emptyDir": {}},
        # What automounting would give, to the sidecar alone: a bound token and the
        # cluster CA the kubeconfig names.
        {
            "name": "crowdsec-jobs-token",
            "projected": {
                "sources": [
                    {
                        "serviceAccountToken": {
                            "path": "token",
                            "expirationSeconds": 3607,
                        }
                    },
                    {
                        "configMap": {
                            "name": "kube-root-ca.crt",
                            "items": [{"key": "ca.crt", "path": "ca.crt"}],
                        }
                    },
                ]
            },
        },
    ]


def service(ctx: Context) -> Manifest:
    """The `crowdsec` Service: the LAPI, AppSec, the engine's metrics and the sidecar's.

    The `jobs-metrics` port is the check exporter the `crowdsec-jobs` scrape job reads.
    """
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "crowdsec", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": "crowdsec"},
            "ports": [
                {
                    "name": "lapi",
                    "port": ctx["crowdsec_k8s_lapi_port"],
                    "targetPort": "lapi",
                },
                {
                    "name": "appsec",
                    "port": ctx["crowdsec_k8s_appsec_port"],
                    "targetPort": "appsec",
                },
                {
                    "name": "metrics",
                    "port": metrics_port(ctx["services"], "crowdsec"),
                    "targetPort": "metrics",
                },
                {
                    "name": "jobs-metrics",
                    "port": metrics_port(ctx["services"], "crowdsec-jobs"),
                    "targetPort": "jobs-metrics",
                },
            ],
        },
    }
