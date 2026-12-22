"""scrutiny's manifests: the web, InfluxDB with its fence, the collector and the routes."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

INFLUXDB = "scrutiny-influxdb"
INFLUXDB_PORT = 8086
WEB = "scrutiny-web"
WEB_PORT = 8080
COLLECTOR = "scrutiny-collector"
CREDENTIALS = "scrutiny-influxdb-credentials"
# The Services sit in `influxdb.yaml` and `web.yaml`.
OMITTED_DEFAULTS = ["service.yaml"]
NO_RESTART = {
    "scrutiny-influxdb": "InfluxDB reads its credentials only at first-run setup, and it is a "
    "Recreate Deployment",
    "scrutiny-collector": "kubelet syncs the collector's ConfigMap directory, and each cron run "
    "re-reads it",
}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "collector-configmap.yaml": [collector_configmap(ctx)],
        "collector-daemonset.yaml": [collector(ctx)],
        "influxdb.yaml": [influxdb(ctx), edge.service(ctx, INFLUXDB, INFLUXDB_PORT)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        # Here and not in netpol-baseline: scrutiny-web panics when InfluxDB is unreachable.
        "networkpolicy-influxdb.yaml": [influxdb_fence(ctx)],
        "web.yaml": [web(ctx), web_service(ctx)],
    }


def web_service(ctx: Context) -> Manifest:
    """The Service `scrutiny`, the entry's name, which selects the `scrutiny-web` pods.

    The routes and `COLLECTOR_API_ENDPOINT` resolve that name.
    """
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "scrutiny", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": WEB},
            "ports": [{"port": ctx["container_item"]["port"], "targetPort": WEB_PORT}],
        },
    }


def _credentials_volume(name: str) -> Manifest:
    # Mode 0444: the files are root-owned and the processes drop root.
    return {"name": name, "secret": {"secretName": CREDENTIALS, "defaultMode": 0o444}}


def _pod_metadata(app: str) -> Manifest:
    return {"labels": {"app": app, "netpol-baseline": "enforced"}}


def collector_configmap(ctx: Context) -> Manifest:
    """The collector's scan list, pinned to the NVMe.

    The host's /dev holds Longhorn iSCSI disks that smartctl errors on.
    `allow_listed_devices` restricts the scan, where a `devices:` list only customises the
    entries the scan found.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "scrutiny-collector-config",
            "namespace": ctx["k8s_namespace"],
        },
        "data": {
            "collector.yaml": "version: 1\nallow_listed_devices:\n  - /dev/nvme0\n"
        },
    }


def collector(ctx: Context) -> Manifest:
    container = {
        "name": "collector",
        "image": ctx["scrutiny_k8s_collector_image"],
        "imagePullPolicy": "IfNotPresent",
        # Privileged: capabilities plus a CharDevice hostPath are not enough, because the
        # device cgroup refuses the open, and k8s has no per-device grant short of a
        # device plugin.
        "securityContext": {
            "privileged": True,
            **workload.root_filesystem(
                writable_root="the image entrypoint writes /env.sh and edits /etc/cron.d/scrutiny in place",
            ),
        },
        "env": [
            # The in-cluster Service, so no route and no Authelia sit in the path.
            {
                "name": "COLLECTOR_API_ENDPOINT",
                "value": f"http://scrutiny:{ctx['container_item']['port']}",
            },
            {
                "name": "COLLECTOR_CRON_SCHEDULE",
                "value": ctx["scrutiny_k8s_collector_cron"],
            },
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "volumeMounts": [
            {
                "name": "scrutiny-collector-udev",
                "mountPath": "/run/udev",
                "readOnly": True,
            },
            {"name": "scrutiny-collector-nvme", "mountPath": "/dev/nvme0"},
            {"name": "scrutiny-collector-config", "mountPath": "/opt/scrutiny/config"},
        ],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="256Mi", cpu_request="50m", mem_request="32Mi"
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": COLLECTOR, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"matchLabels": {"app": COLLECTOR}},
            "template": {
                "metadata": _pod_metadata(COLLECTOR),
                "spec": {
                    # The collector never calls the API server, and a privileged pod
                    # should not mount a token.
                    **workload.pod_shell("homelab-best-effort"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "scrutiny-collector-udev",
                            "hostPath": {"path": "/run/udev"},
                        },
                        {
                            "name": "scrutiny-collector-nvme",
                            "hostPath": {"path": "/dev/nvme0", "type": "CharDevice"},
                        },
                        {
                            "name": "scrutiny-collector-config",
                            "configMap": {"name": "scrutiny-collector-config"},
                        },
                    ],
                },
            },
        },
    }


def _deployment(ctx: Context, app: str, pod: Manifest) -> Manifest:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": app, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # An RWO claim: a rolling update deadlocks on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": app}},
            "template": {
                "metadata": _pod_metadata(app),
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    **pod,
                },
            },
        },
    }


def influxdb(ctx: Context) -> Manifest:
    """The time-series store for SMART history, which only the web reads.

    The `INIT_*` env is read on first-run setup alone, and skipped once `influxd.bolt`
    exists.
    """

    def env(name: str, value: str) -> Manifest:
        return {"name": f"DOCKER_INFLUXDB_INIT_{name}", "value": value}

    ping = {"exec": {"command": ["influx", "ping"]}}
    container = {
        "name": "influxdb",
        "image": ctx["scrutiny_k8s_influxdb_image"],
        "imagePullPolicy": "IfNotPresent",
        # The entrypoint chowns the data directory, then drops root through setpriv.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"],
        ),
        "env": [
            env("MODE", "setup"),
            env("USERNAME", "admin"),
            env("PASSWORD_FILE", "/etc/influxdb-secrets/influxdb_admin_password"),
            env("ORG", "scrutiny"),
            env("BUCKET", "metrics"),
            env("ADMIN_TOKEN_FILE", "/etc/influxdb-secrets/influxdb_token"),
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "ports": [{"name": "http", "containerPort": INFLUXDB_PORT}],
        "volumeMounts": [
            {"name": "scrutiny-influxdb-data", "mountPath": "/var/lib/influxdb2"},
            # An emptyDir for the image's VOLUME /etc/influxdb2: the web uses token auth
            # and never reads it.
            {"name": "scrutiny-influxdb-cli-config", "mountPath": "/etc/influxdb2"},
            # First-run setup writes its init config to /tmp/config.json.
            {"name": "scrutiny-influxdb-tmp", "mountPath": "/tmp"},
            # /etc, not /run/secrets: the latter shadows the ServiceAccount token, and
            # runc cannot mount it.
            {
                "name": "scrutiny-influxdb-credentials",
                "mountPath": "/etc/influxdb-secrets",
                "readOnly": True,
            },
        ],
        "readinessProbe": {**ping, "initialDelaySeconds": 10, "periodSeconds": 15},
        "livenessProbe": {**ping, "initialDelaySeconds": 60, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="2048Mi", cpu_request="100m", mem_request="384Mi"
        ),
    }
    return _deployment(
        ctx,
        INFLUXDB,
        {
            "containers": [container],
            "volumes": [
                {
                    "name": "scrutiny-influxdb-data",
                    "persistentVolumeClaim": {
                        "claimName": ctx["scrutiny_k8s_influxdb_claim"]
                    },
                },
                {"name": "scrutiny-influxdb-cli-config", "emptyDir": {}},
                {"name": "scrutiny-influxdb-tmp", "emptyDir": {}},
                _credentials_volume("scrutiny-influxdb-credentials"),
            ],
        },
    )


def influxdb_fence(ctx: Context) -> Manifest:
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": INFLUXDB, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "podSelector": {"matchLabels": {"app": INFLUXDB}},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {"app": WEB}}}],
                    "ports": [{"port": INFLUXDB_PORT, "protocol": "TCP"}],
                }
            ],
        },
    }


def web(ctx: Context) -> Manifest:
    image = {"image": ctx["scrutiny_k8s_web_image"], "imagePullPolicy": "IfNotPresent"}
    setup = f"http://{INFLUXDB}:{INFLUXDB_PORT}/api/v2/setup"
    # scrutiny-web panics when InfluxDB is down at startup, before any probe runs. The wait
    # gates on the Service, which has no endpoint until `influx ping` passes. It needs -f,
    # because curl exits 0 on a 5xx.
    wait = {
        "name": "wait-for-influxdb",
        **image,
        "command": [
            "/bin/sh",
            "-c",
            f"i=0; until curl -sf --max-time 5 -o /dev/null {setup}; do\n"
            "  i=$((i+1));\n"
            f'  [ "$i" -ge 60 ] && echo "{INFLUXDB} still unreachable after 120s" >&2 '
            "&& exit 1;\n"
            "  sleep 2;\n"
            f'done; echo "{INFLUXDB} reachable after $((i*2))s"',
        ],
        "securityContext": workload.hardened_security_context(),
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    health = {"httpGet": {"path": "/api/health", "port": WEB_PORT}}
    container = {
        "name": "web",
        **image,
        # Scrutiny reads no `_FILE` variable, so a wrapper exports the token from the
        # Secret mount and keeps it off the pod spec. Scrutiny's own shoutrrr alert is
        # unused: monitor-bridge's check_scrutiny is the one pager.
        "command": [
            "/bin/sh",
            "-c",
            'export SCRUTINY_WEB_INFLUXDB_TOKEN="$(cat /etc/scrutiny-secrets/influxdb_token)"; '
            "exec /opt/scrutiny/bin/scrutiny start",
        ],
        # Root, writing its SQLite config database and WAL in the claim's mount.
        "securityContext": workload.hardened_security_context(add=["DAC_OVERRIDE"]),
        "env": [
            {"name": "SCRUTINY_WEB_INFLUXDB_HOST", "value": INFLUXDB},
            {"name": "SCRUTINY_WEB_INFLUXDB_PORT", "value": str(INFLUXDB_PORT)},
            {"name": "SCRUTINY_WEB_INFLUXDB_ORG", "value": "scrutiny"},
            {"name": "SCRUTINY_WEB_INFLUXDB_BUCKET", "value": "metrics"},
            {"name": "TZ", "value": ctx["tz"]},
        ],
        "ports": [{"name": "http", "containerPort": WEB_PORT}],
        "volumeMounts": [
            {"name": "scrutiny-web-config", "mountPath": "/opt/scrutiny/config"},
            # SQLite's temp files: without a writable /tmp it falls back to the read-only
            # working directory.
            {"name": "scrutiny-web-tmp", "mountPath": "/tmp"},
            # /etc, not /run/secrets, for the reason on the InfluxDB mount.
            {
                "name": "scrutiny-web-credentials",
                "mountPath": "/etc/scrutiny-secrets",
                "readOnly": True,
            },
        ],
        "readinessProbe": {**health, "initialDelaySeconds": 10, "periodSeconds": 10},
        "livenessProbe": {**health, "initialDelaySeconds": 60, "periodSeconds": 30},
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="512Mi", cpu_request="50m", mem_request="64Mi"
        ),
    }
    return _deployment(
        ctx,
        WEB,
        {
            "initContainers": [wait],
            "containers": [container],
            "volumes": [
                {
                    "name": "scrutiny-web-config",
                    "persistentVolumeClaim": {
                        "claimName": ctx["scrutiny_k8s_config_claim"]
                    },
                },
                _credentials_volume("scrutiny-web-credentials"),
                {"name": "scrutiny-web-tmp", "emptyDir": {}},
            ],
        },
    )
