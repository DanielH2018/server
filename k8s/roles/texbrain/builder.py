"""texbrain's manifests: its Deployment, its outbound policy, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, rate_limit="rate-limit-tft-assistant"
        ),
        "networkpolicy.yaml": [edge.egress(ctx, "texbrain", internet=False)],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["texbrain_k8s_uid"]
    probe = {"path": "/", "port": port}
    container = {
        "name": "texbrain",
        "image": ctx["texbrain_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "nginx-cache", "mountPath": "/var/cache/nginx"},
            {"name": "nginx-tmp", "mountPath": "/etc/nginx/tmp"},
            # Mount /tmp too: nginx creates proxy_temp there at startup, and the pod
            # crashloops without it.
            {"name": "nginx-run", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": probe,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": probe,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["texbrain_k8s_cpu_limit"],
            mem_limit=ctx["texbrain_k8s_mem_limit"],
            cpu_request=ctx["texbrain_k8s_cpu_request"],
            mem_request=ctx["texbrain_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "texbrain", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "texbrain"}},
            "template": {
                "metadata": {
                    "labels": {"app": "texbrain", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {"name": "nginx-cache", "emptyDir": {}},
                        {"name": "nginx-tmp", "emptyDir": {}},
                        {"name": "nginx-run", "emptyDir": {}},
                    ],
                },
            },
        },
    }
