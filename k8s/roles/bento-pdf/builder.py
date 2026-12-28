"""bento-pdf's manifests: its Deployment, its outbound policy, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [edge.egress(ctx, "bento-pdf", internet=False)],
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    uid = ctx["bento_pdf_k8s_uid"]
    root = {"path": "/", "port": port}
    container = {
        "name": "bento-pdf",
        "image": ctx["bento_pdf_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        # The scratch directories nginx needs under a read-only rootfs. The SPA has no
        # other state.
        "volumeMounts": [
            {"name": "nginx-cache", "mountPath": "/var/cache/nginx"},
            {"name": "nginx-tmp", "mountPath": "/etc/nginx/tmp"},
        ],
        "readinessProbe": {
            "httpGet": root,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": root,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["bento_pdf_k8s_cpu_limit"],
            mem_limit=ctx["bento_pdf_k8s_mem_limit"],
            cpu_request=ctx["bento_pdf_k8s_cpu_request"],
            mem_request=ctx["bento_pdf_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "bento-pdf", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "bento-pdf"}},
            "template": {
                "metadata": {
                    "labels": {"app": "bento-pdf", "netpol-baseline": "enforced"}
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
                    ],
                },
            },
        },
    }
