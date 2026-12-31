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
        # nginx gzips the 1.8 MB WebAssembly engine on a cold request; the limit covers that.
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="256Mi", cpu_request="50m", mem_request="32Mi"
        ),
    }
    return workload.deployment(
        ctx,
        "texbrain",
        {**workload.spec_shell("RollingUpdate"), "replicas": 1},
        {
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
        labels={"netpol-baseline": "enforced"},
    )
