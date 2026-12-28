"""docs' manifests: the nginx config, the Deployment, its outbound policy, and its entry's Service and routes."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest

CONF = "docs-nginx-conf"
SITE = "docs-site"
CACHE = "docs-nginx-cache"
TMP = "docs-nginx-tmp"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [edge.egress(ctx, "docs", internet=False)],
        "service.yaml": [edge.default_service(ctx)],
    }


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "docs-nginx", "namespace": ctx["k8s_namespace"]},
        "data": {"default.conf": payload(ctx, "config/default.conf.j2")},
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    # nginx answers /healthz itself, so an unbuilt site still passes its probes.
    health = {"path": "/healthz", "port": port}
    container = {
        "name": "docs",
        "image": ctx["docs_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "env": [{"name": "TZ", "value": ctx["tz"]}],
        "securityContext": workload.hardened_security_context(),
        "ports": [{"containerPort": port}],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 3,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 10,
            "periodSeconds": 30,
            "failureThreshold": 3,
        },
        "volumeMounts": [
            {"name": CONF, "mountPath": "/etc/nginx/conf.d", "readOnly": True},
            {"name": SITE, "mountPath": "/usr/share/nginx/html", "readOnly": True},
            # nginx's cache and temp paths, which readOnlyRootFilesystem blocks.
            {"name": CACHE, "mountPath": "/var/cache/nginx"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["docs_k8s_cpu_limit"],
            mem_limit=ctx["docs_k8s_mem_limit"],
            cpu_request=ctx["docs_k8s_cpu_request"],
            mem_request=ctx["docs_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "docs", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "docs"}},
            "template": {
                "metadata": {"labels": {"app": "docs", "netpol-baseline": "enforced"}},
                "spec": {
                    # best-effort: a read-only documentation viewer loses an eviction race
                    # to every workload that serves state.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                        non_root=True,
                    ),
                    # A hostPath is node-local: unpinned, the pod serves an empty tree that
                    # reads as a broken build.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["docs_k8s_node"]},
                    "containers": [container],
                    "volumes": [
                        {"name": CONF, "configMap": {"name": "docs-nginx"}},
                        # `Directory`, not `DirectoryOrCreate`: the kubelet would create
                        # it as root, and the build script could not write.
                        {
                            "name": SITE,
                            "hostPath": {
                                "path": ctx["docs_host_site_dir"],
                                "type": "Directory",
                            },
                        },
                        {"name": CACHE, "emptyDir": {}},
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }
