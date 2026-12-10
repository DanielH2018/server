"""nut-exporter's manifests: the exporter Deployment and its scrape Service."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port

NAME = "nut-exporter"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    port = metrics_port(ctx["services"], "nut")
    return {
        "deployment.yaml": [deployment(ctx, port)],
        # A scrape target only: the pages carry no login and nothing a person reads.
        "service.yaml": [edge.service(ctx, NAME, port, port_name="metrics")],
    }


def deployment(ctx: Context, port: int) -> Manifest:
    """A NUT network client that reads upsd anonymously, so it holds no secret.

    A Deployment of its own, because the nut pod is privileged, `Recreate` and pinned: as a
    sidecar there, each exporter bump would restart the shutdown chain.
    """
    container = {
        "name": NAME,
        "image": ctx["nut_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            f"--nut.server=nut.{ctx['k8s_namespace']}.svc.cluster.local",
            "--nut.serverport=3493",
            f"--nut.vars_enable={','.join(ctx['nut_exporter_k8s_variables'])}",
            f"--web.listen-address=:{port}",
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [{"name": "TZ", "value": ctx["tz"]}],
        "ports": [{"name": "metrics", "containerPort": port}],
        # tcpSocket: /ups_metrics fails whenever upsd is unreachable, which would crash-loop
        # this pod on every nut restart, and tests/k8s/rendered_properties/
        # _scrape_property_rows.py refuses an httpGet on /metrics below a 300s period.
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 30,
            "failureThreshold": 3,
        },
        "readinessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 3,
            "periodSeconds": 10,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["nut_exporter_k8s_cpu_limit"],
            mem_limit=ctx["nut_exporter_k8s_mem_limit"],
            cpu_request=ctx["nut_exporter_k8s_cpu_request"],
            mem_request=ctx["nut_exporter_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    # Metrics, not power protection: the UPS keeps working without this pod.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        non_root=True,
                    ),
                    # upsd is one ClusterIP hop from either node, so this is a preference.
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                },
            },
        },
    }
