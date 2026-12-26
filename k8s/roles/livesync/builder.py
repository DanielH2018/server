"""livesync's manifests: CouchDB, its `local.ini`, its Service and its outbound policy."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest


# Traefik's file-provider gate (traefik/builder_lib/configs.py:livesync_gate) routes it.
OMITTED_DEFAULTS = ["ingressroute.yaml"]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "networkpolicy.yaml": [edge.internet_only_egress(ctx, "livesync")],
        "service.yaml": [edge.default_service(ctx)],
    }


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "livesync-config", "namespace": ctx["k8s_namespace"]},
        "data": {"local.ini": payload(ctx, "config/local.ini.j2")},
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    local_d = {"name": "livesync-local-d", "mountPath": "/opt/couchdb/etc/local.d"}
    # local.d must be writable: CouchDB's entrypoint writes docker.ini there, so it is an
    # emptyDir copy. Not a seeded volume, since that would freeze a stale docker.ini into
    # the claim.
    seed_config = {
        "name": "seed-config",
        "image": ctx["livesync_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "sh",
            "-c",
            "cp /config/local.ini /opt/couchdb/etc/local.d/local.ini",
        ],
        "volumeMounts": [{"name": "livesync-config", "mountPath": "/config"}, local_d],
        "securityContext": workload.hardened_security_context(),
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    # An exec probe: require_valid_user makes `/` and `/_up` answer 401, which httpGet
    # counts as failure.
    probe = {
        "command": [
            "sh",
            "-c",
            f'curl -sf -u "admin:$COUCHDB_PASSWORD" http://127.0.0.1:{port}/_up',
        ]
    }
    container = {
        "name": "couchdb",
        "image": ctx["livesync_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # FOWNER is required: the entrypoint chmods the claim's lost+found after its chown
        # pass, and without FOWNER that fails EPERM and `set -e` kills the container with
        # nothing logged. KILL lets root's tini pass the stop signal to CouchDB: without it tini
        # exits on the refusal, and CouchDB dies with it.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER", "KILL"],
        ),
        "env": [
            {"name": "COUCHDB_USER", "value": "admin"},
            {
                "name": "COUCHDB_PASSWORD",
                "valueFrom": {
                    "secretKeyRef": {"name": "livesync", "key": "COUCHDB_PASSWORD"}
                },
            },
        ],
        "volumeMounts": [
            {"name": "livesync-data", "mountPath": "/opt/couchdb/data"},
            local_d,
        ],
        "readinessProbe": {
            "exec": probe,
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "exec": probe,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["livesync_k8s_cpu_limit"],
            mem_limit=ctx["livesync_k8s_mem_limit"],
            cpu_request=ctx["livesync_k8s_cpu_request"],
            mem_request=ctx["livesync_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "livesync", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # A ReadWriteOnce claim with one replica: a rolling update would deadlock on
            # the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "livesync"}},
            "template": {
                "metadata": {
                    "labels": {"app": "livesync", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    "initContainers": [seed_config],
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "livesync-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["livesync_k8s_claim"]
                            },
                        },
                        {
                            "name": "livesync-config",
                            "configMap": {"name": "livesync-config"},
                        },
                        {"name": "livesync-local-d", "emptyDir": {}},
                    ],
                },
            },
        },
    }
