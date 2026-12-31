"""pihole-exporter's manifests: the exporter Deployment and its scrape Service."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import metrics_port

# DECIDED: this role stays, because Homepage's Pi-hole tile reads its series through Prometheus.
# No alert or dashboard names a `pihole_*` metric, so a search of those alone finds no reader.
NAME = "pihole-exporter"
# A `pihole_password` rotation rolls this pod.
OUTSIDE_SECRETS = {"pihole-env": ["pihole_password"]}


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    port = metrics_port(ctx["services"], "pihole")
    return {
        "deployment.yaml": [deployment(ctx, port)],
        "service.yaml": [edge.service(ctx, NAME, port, port_name="metrics")],
    }


def deployment(ctx: Context, port: int) -> Manifest:
    """The exporter, which logs in to both Pi-holes with pihole's own admin password.

    PIHOLE_PASSWORD comes from pihole's `pihole-env` Secret, hence `depends_on: [pihole]`.
    """
    container = {
        "name": NAME,
        "image": ctx["pihole_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {
                "name": "PIHOLE_HOSTNAME",
                "value": ",".join(ctx["pihole_exporter_k8s_targets"]),
            },
            workload.secret_env(
                "PIHOLE_PASSWORD", "pihole-env", "FTLCONF_webserver_api_password"
            ),
            # The port it dials on the Pi-holes, not the one it serves.
            {"name": "PIHOLE_PORT", "value": str(ctx["container_item"]["port"])},
            {"name": "PIHOLE_PROTOCOL", "value": "http"},
            # Every client, not the ten busiest: the DNS history holds each client's queries.
            {"name": "TOP_CLIENTS_COUNT", "value": "50"},
            {"name": "PORT", "value": str(port)},
        ],
        "ports": [{"name": "metrics", "containerPort": port}],
        # tcpSocket, not httpGet /metrics: a metrics probe under a 300s period is refused by
        # a test.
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
            cpu_limit=ctx["pihole_exporter_k8s_cpu_limit"],
            mem_limit=ctx["pihole_exporter_k8s_mem_limit"],
            cpu_request=ctx["pihole_exporter_k8s_cpu_request"],
            mem_request=ctx["pihole_exporter_k8s_mem_request"],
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
                    # Dashboards, not resolution. DNS keeps working when this pod does not.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        non_root=True,
                    ),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                },
            },
        },
    }
