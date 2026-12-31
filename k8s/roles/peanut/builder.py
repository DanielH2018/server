"""peanut's manifests: the PeaNUT Deployment, its Secret, its Service and its routes."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

NAME = "peanut"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "secret.yaml": [secret(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def secret(ctx: Context) -> Manifest:
    """The web login, its session key and the password of PeaNUT's upsd login.

    The upsd login is the read-only `homeassistant` one. The `upsmon` primary login would
    let a reader of this Secret power off both nodes.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "peanut-secrets", "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": {
            "WEB_USERNAME": ctx["peanut_username"],
            "WEB_PASSWORD": ctx["peanut_password"],
            "AUTH_SECRET": ctx["peanut_auth_secret"],
            "PASSWORD": ctx["nut_ha_password"],
        },
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]

    def secret_env(key: str) -> Manifest:
        return {
            "name": key,
            "valueFrom": {"secretKeyRef": {"name": "peanut-secrets", "key": key}},
        }

    container = {
        "name": NAME,
        "image": ctx["peanut_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(),
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            secret_env("WEB_USERNAME"),
            secret_env("WEB_PASSWORD"),
            # Signs the login session. Unset, each boot makes a new key and ends every session.
            secret_env("AUTH_SECRET"),
            {"name": "NUT_HOST", "value": "nut"},
            {"name": "NUT_PORT", "value": str(ctx["peanut_k8s_nut_port"])},
            {"name": "USERNAME", "value": "homeassistant"},
            secret_env("PASSWORD"),
            # PeaNUT then writes no settings.yml, so the settings page saves nothing.
            {"name": "DISABLE_CONFIG_FILE", "value": "true"},
        ],
        "volumeMounts": [
            # auth.yaml is written again at every boot, so /app/config is writable scratch.
            {"name": "peanut-app-config", "mountPath": "/app/config"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": {"path": "/", "port": port},
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["peanut_k8s_cpu_limit"],
            mem_limit=ctx["peanut_k8s_mem_limit"],
            cpu_request=ctx["peanut_k8s_cpu_request"],
            mem_request=ctx["peanut_k8s_mem_request"],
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
                    # No runAsUser: the image's own non-root user serves the page. fsGroup
                    # makes the /app/config emptyDir group-writable without knowing that UID.
                    **workload.pod_shell("homelab-best-effort", fs_group=1000),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [{"name": "peanut-app-config", "emptyDir": {}}],
                },
            },
        },
    }
