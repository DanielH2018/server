"""ical-proxy's manifests: its Deployment, the ConfigMap holding its app, and its Service."""

from renderer.builders import edge, workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest

SCRIPT = "ical-proxy-script"

# Google's US holidays calendar. The address is public, so it is no secret.
HOLIDAYS_ICS_URL = (
    "https://calendar.google.com/calendar/ical/"
    "en.usa%23holiday%40group.v.calendar.google.com/public/basic.ics"
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "script-configmap.yaml": [script_configmap(ctx)],
        # DECIDED: no Traefik route. Every caller reaches the Service in-cluster, where the
        # pod-level NetworkPolicy tells callers apart; through Traefik every caller carries
        # Traefik's identity, and the feeds are private and unauthenticated.
        "service.yaml": [edge.default_service(ctx)],
    }


def script_configmap(ctx: Context) -> Manifest:
    """The app, which the pod mounts at /app over an image that holds its packages alone."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": SCRIPT, "namespace": ctx["k8s_namespace"]},
        "data": role_scripts(
            ctx,
            "files/ical_proxy.py",
            image_packages=("flask", "icalendar", "requests"),
        ),
    }


def deployment(ctx: Context) -> Manifest:
    port = {"port": 5000}
    container = {
        "name": "ical-proxy",
        "image": workload.built_image(ctx, "ical-proxy"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/ical_proxy.py"],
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
        "volumeMounts": [
            {"name": SCRIPT, "mountPath": "/app", "readOnly": True},
            {"name": "ical-proxy-tmp", "mountPath": "/tmp"},
        ],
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
                    "volumes": [
                        {"name": SCRIPT, "configMap": {"name": SCRIPT}},
                        {"name": "ical-proxy-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
