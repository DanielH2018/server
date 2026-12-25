"""littlelink's manifests: the public link-in-bio page, and the Service and routes of its entry."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

AVATAR = "https://i.imgur.com/HAq1SNZ.jpg"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [edge.internet_only_egress(ctx, "littlelink")],
        "service.yaml": [edge.default_service(ctx)],
    }


def page_env(ctx: Context) -> list[Manifest]:
    """The page's whole content, which the image reads from its environment."""
    env = {
        "META_TITLE": "Daniel Hunter",
        "META_DESCRIPTION": "Software Engineer",
        "META_AUTHOR": "Daniel Hunter",
        "META_KEYWORDS": "Engineering",
        "LANG": "en",
        "META_INDEX_STATUS": "all",
        "OG_SITE_NAME": "Daniel Hunter",
        "OG_TITLE": "Daniel Hunter",
        "OG_DESCRIPTION": "The home of Daniel Hunter",
        "OG_URL": f"https://www.{ctx['domain']}",
        "OG_IMAGE": AVATAR,
        "OG_IMAGE_WIDTH": "400",
        "OG_IMAGE_HEIGHT": "400",
        "THEME": "Dark",
        "FAVICON_URL": AVATAR,
        "AVATAR_URL": AVATAR,
        "AVATAR_2X_URL": AVATAR,
        "AVATAR_ALT": "Daniel Hunter Profile Pic",
        "NAME": "Daniel Hunter",
        "BIO": "Software Engineer @ Lithic Inc.",
        # The buttons named here go first, in this order. Each name is an env variable below.
        "BUTTON_ORDER": "GITHUB,LINKED_IN",
        "GITHUB": "https://github.com/DanielH2018",
        "LINKED_IN": "https://www.linkedin.com/in/danielrhunter/",
    }
    return [{"name": name, "value": value} for name, value in env.items()]


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    root = {"path": "/", "port": port}
    container = {
        "name": "littlelink",
        "image": ctx["littlelink_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(),
        "env": page_env(ctx),
        # Defensive cover for Node's os.tmpdir under a read-only rootfs.
        "volumeMounts": [{"name": "littlelink-tmp", "mountPath": "/tmp"}],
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
            cpu_limit=ctx["littlelink_k8s_cpu_limit"],
            mem_limit=ctx["littlelink_k8s_mem_limit"],
            cpu_request=ctx["littlelink_k8s_cpu_request"],
            mem_request=ctx["littlelink_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "littlelink", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "littlelink"}},
            "template": {
                "metadata": {
                    "labels": {"app": "littlelink", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No runAsUser on purpose: the image's own default user serves this page.
                    **workload.pod_shell("homelab-best-effort"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [{"name": "littlelink-tmp", "emptyDir": {}}],
                },
            },
        },
    }
