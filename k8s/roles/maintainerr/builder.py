"""maintainerr's manifests: its Deployment, its outbound policy, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import entry_port

# The apps it reads and acts through. Each connection is in its database.
CONNECTED_APPS = ("jellyfin", "sonarr", "radarr")


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [
            edge.egress(
                ctx,
                "maintainerr",
                [
                    edge.app_rule(app, entry_port(ctx["services"], app))
                    for app in CONNECTED_APPS
                ],
            )
        ],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["maintainerr_k8s_uid"]
    container = {
        "name": "maintainerr",
        "image": ctx["maintainerr_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "env": [{"name": "TZ", "value": ctx["tz"]}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            # The database, the logs and the UI bundle start.sh copies and rewrites on every boot.
            {"name": "maintainerr-data", "mountPath": "/opt/data"},
            {"name": "maintainerr-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/api/health/ready", "port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
            "timeoutSeconds": 3,
        },
        "livenessProbe": {
            "httpGet": {"path": "/api/health/live", "port": port},
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
            "timeoutSeconds": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["maintainerr_k8s_cpu_limit"],
            mem_limit=ctx["maintainerr_k8s_mem_limit"],
            cpu_request=ctx["maintainerr_k8s_cpu_request"],
            mem_request=ctx["maintainerr_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "maintainerr", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: the data PVC is ReadWriteOnce, and two instances would both act on the
            # library.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "maintainerr"}},
            "template": {
                "metadata": {
                    "labels": {"app": "maintainerr", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    # Maintainerr acts on media only through the Sonarr, Radarr and Jellyfin
                    # APIs and mounts no media-data, so nothing pins it to daniel-box, which
                    # runs short of memory.
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "maintainerr-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["maintainerr_k8s_claim"]
                            },
                        },
                        {"name": "maintainerr-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
