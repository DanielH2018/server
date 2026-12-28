"""ical-proxy's manifests: its Deployment and the Service of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

# Google's US holidays calendar. The address is public, so it is no secret.
HOLIDAYS_ICS_URL = (
    "https://calendar.google.com/calendar/ical/"
    "en.usa%23holiday%40group.v.calendar.google.com/public/basic.ics"
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        # DECIDED: no Traefik route. Every caller reaches the Service in-cluster, where the
        # pod-level NetworkPolicy tells callers apart; through Traefik every caller carries
        # Traefik's identity, and the feeds are private and unauthenticated.
        "service.yaml": [edge.default_service(ctx)],
    }


def deployment(ctx: Context) -> Manifest:
    port = {"port": 5000}
    container = {
        "name": "ical-proxy",
        "image": workload.built_image(ctx, "ical-proxy"),
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": 5000}],
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {"name": "REFRESH_INTERVAL", "value": "900"},
            {"name": "HOLIDAYS_ICS_URL", "value": HOLIDAYS_ICS_URL},
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
            {"name": "PYTHONUNBUFFERED", "value": "1"},
        ],
        "envFrom": [{"secretRef": {"name": "ical-proxy-env"}}],
        # The uid is pinned: `runAsNonRoot` alone makes the kubelet REFUSE an image that
        # names its user.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000
        ),
        "volumeMounts": [{"name": "ical-proxy-tmp", "mountPath": "/tmp"}],
        "readinessProbe": {
            "tcpSocket": port,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": port,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["ical_proxy_k8s_cpu_limit"],
            mem_limit=ctx["ical_proxy_k8s_mem_limit"],
            cpu_request=ctx["ical_proxy_k8s_cpu_request"],
            mem_request=ctx["ical_proxy_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "ical-proxy", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "ical-proxy"}},
            "template": {
                "metadata": {
                    "labels": {"app": "ical-proxy", "netpol-baseline": "enforced"},
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [{"name": "ical-proxy-tmp", "emptyDir": {}}],
                },
            },
        },
    }
