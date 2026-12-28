"""karma's manifests: its config, its Deployment, its outbound policy, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [outbound(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def outbound(ctx: Context) -> Manifest:
    """Karma reads Alertmanager, and Prometheus for an alert's history graph."""
    namespace = ctx["k8s_observability_namespace"]
    return edge.egress(
        ctx,
        "karma",
        [
            edge.app_rule("alertmanager", 9093, namespace),
            edge.app_rule("prometheus", 9090, namespace),
        ],
        internet=False,
    )


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "karma-config", "namespace": ctx["k8s_namespace"]},
        "data": {"karma.yaml": payload(ctx, "config/karma.yaml.j2")},
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["karma_k8s_uid"]
    # /health bypasses karma's Remote-User header auth, which every other path requires.
    health = {"path": "/health", "port": port}
    container = {
        "name": "karma",
        "image": ctx["karma_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "env": [{"name": "CONFIG_FILE", "value": "/etc/karma/karma.yaml"}],
        "ports": [{"containerPort": port}],
        "volumeMounts": [
            {"name": "karma-config", "mountPath": "/etc/karma", "readOnly": True}
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["karma_k8s_cpu_limit"],
            mem_limit=ctx["karma_k8s_mem_limit"],
            cpu_request=ctx["karma_k8s_cpu_request"],
            mem_request=ctx["karma_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "karma", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "karma"}},
            "template": {
                "metadata": {"labels": {"app": "karma", "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-standard",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "containers": [container],
                    "volumes": [
                        {"name": "karma-config", "configMap": {"name": "karma-config"}}
                    ],
                },
            },
        },
    }
