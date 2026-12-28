"""homepage's manifests: its config Secret, icons, RBAC, Deployment, outbound policy and routes."""

from renderer.builders import edge, workload
from renderer.builders.payload import opaque_secret, payload, role_file_base64
from renderer.builders.role import Context, Manifest

CONFIG_FILES = [
    "settings.yaml",
    "bookmarks.yaml",
    "widgets.yaml",
    "custom.css",
    "custom.js",
    "services.yaml",
    "docker.yaml",
    "kubernetes.yaml",
]

# Only the icons a tile or bookmark names. anilist, karma, tactics-tools and tft-assistant
# have no dashboard-icons entry (404 at the CDN). hass, mail and octocat are the CDN's home-assistant,
# gmail and github SVGs, self-hosted under names without those words: the operator's work
# machine fails to load a CDN URL that contains them. Every other icon is referenced by bare
# name from the CDN. A listed name missing from files/ fails the render.
ICONS = [
    "anilist.png",
    "hass.svg",
    "karma.png",
    "mail.svg",
    "octocat.svg",
    "tactics-tools.svg",
    "tft-assistant.svg",
]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "icons-configmap.yaml": [icons_configmap(ctx)],
        # /api/hash carries each pod's start time, and the page reloads whenever it changes,
        # so a browser that alternates between the two pods reloads over and over.
        "ingressroute.yaml": edge.default_ingressroutes(ctx, sticky=True),
        "networkpolicy.yaml": [outbound(ctx)],
        "rbac.yaml": rbac(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def outbound(ctx: Context) -> Manifest:
    """Every address a widget reads. The weather and one calendar come from the internet."""
    return edge.egress(
        ctx,
        "homepage",
        [
            *(
                edge.app_rule(entry["name"], entry["port"])
                for entry in ctx["services"]
                if entry.get("homepage_widget")
            ),
            edge.app_rule("prometheus", 9090, ctx["k8s_observability_namespace"]),
            edge.lan_route_rule(),
            edge.api_server_rule(ctx),
        ],
    )


def config_secret(ctx: Context) -> Manifest:
    return opaque_secret(
        ctx,
        "homepage-config",
        {name: payload(ctx, f"config/{name}.j2") for name in CONFIG_FILES},
    )


def icons_configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "homepage-icons", "namespace": ctx["k8s_namespace"]},
        "binaryData": {icon: role_file_base64(ctx, f"files/{icon}") for icon in ICONS},
    }


def rbac(ctx: Context) -> list[Manifest]:
    """The account the kubernetes widgets read through, and its cluster-wide read.

    Without it a widget shows an empty tile, not an error. The grant is narrower than
    headlamp's: node and pod shape, and metrics.
    """
    namespace = ctx["k8s_namespace"]
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": "homepage", "namespace": namespace},
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRole",
            "metadata": {"name": "homepage-read"},
            # No Ingress or IngressRoute read: that backs homepage's service discovery,
            # which `ingress: false` in kubernetes.yaml.j2 turns off. Upstream defaults it
            # on.
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["namespaces", "pods", "nodes"],
                    "verbs": ["get", "list"],
                },
                {
                    "apiGroups": ["metrics.k8s.io"],
                    "resources": ["nodes", "pods"],
                    "verbs": ["get", "list"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": "homepage-read"},
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "ClusterRole",
                "name": "homepage-read",
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": "homepage", "namespace": namespace}
            ],
        },
    ]


def placement() -> Manifest:
    """The pod fields that put one copy on daniel-server and the other on daniel-pi5.

    Every rule is a preference, so a copy starts on daniel-box while either node is down and
    a rollout never waits for daniel-pi5 to return.
    """
    fields = workload.node_affinity_preference("daniel-server", "daniel-pi5")
    fields["affinity"]["podAntiAffinity"] = {
        "preferredDuringSchedulingIgnoredDuringExecution": [
            {
                "weight": 100,
                "podAffinityTerm": {
                    "labelSelector": {"matchLabels": {"app": "homepage"}},
                    # Without it a rollout's old pods push the new ones off both nodes.
                    "matchLabelKeys": ["pod-template-hash"],
                    "topologyKey": "kubernetes.io/hostname",
                },
            }
        ]
    }
    fields["tolerations"] = [
        {
            "key": "homelab/host",
            "operator": "Equal",
            "value": "daniel-pi5",
            "effect": "NoSchedule",
        }
    ]
    return fields


def deployment(ctx: Context) -> Manifest:
    entry, domain = ctx["container_item"], ctx["domain"]
    port = entry["port"]
    hosts = f"homepage.{domain},homepage.local.{domain}"
    # Copy, not mount: homepage seeds its skeleton config into /app/config at startup and
    # that set grows with the image, so a read-only Secret mount crash-loops (EROFS). A
    # writable emptyDir seeded from the Secret keeps the repo's files winning.
    seed_config = {
        "name": "seed-config",
        "image": ctx["k8s_alpine_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-c", "cp -L /config-secret/* /config/"],
        "securityContext": workload.hardened_security_context(),
        "volumeMounts": [
            {
                "name": "homepage-config",
                "mountPath": "/config-secret",
                "readOnly": True,
            },
            {"name": "homepage-config-live", "mountPath": "/config"},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    health = {
        "path": "/api/healthcheck",
        "port": port,
        # A kubelet probe carries the pod IP as Host, which HOMEPAGE_ALLOWED_HOSTS rejects
        # with 400, so pin an allowed Host.
        "httpHeaders": [
            {"name": "Host", "value": f"{entry['hostname']}.local.{domain}"}
        ],
    }
    container = {
        "name": "homepage",
        "image": ctx["homepage_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # Read-only root. docker-entrypoint.sh chowns the /app/config emptyDir to PUID/PGID
        # and su-execs to them. The app writes its config skeleton there, and nothing else
        # but /tmp.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID"]
        ),
        "env": [
            *workload.lsio_env(ctx),
            # Homepage rejects any Host header not listed: the public host and the .local
            # host over WireGuard. The list holds each twice.
            {"name": "HOMEPAGE_ALLOWED_HOSTS", "value": f"{hosts},{hosts}"},
            # No logs/homepage.log: /app/config is memory, and the file logger's rotations
            # would fill it.
            {"name": "LOG_TARGETS", "value": "stdout"},
        ],
        "volumeMounts": [
            {"name": "homepage-config-live", "mountPath": "/app/config"},
            {"name": "homepage-tmp", "mountPath": "/tmp"},
            {
                "name": "homepage-icons",
                "mountPath": "/app/public/icons",
                "readOnly": True,
            },
        ],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["homepage_k8s_cpu_limit"],
            mem_limit=ctx["homepage_k8s_mem_limit"],
            cpu_request=ctx["homepage_k8s_cpu_request"],
            mem_request=ctx["homepage_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "homepage", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 2,
            "selector": {"matchLabels": {"app": "homepage"}},
            "template": {
                "metadata": {
                    "labels": {"app": "homepage", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Without the name the pod uses the `default` account and every
                    # kubernetes widget renders empty, not failing. automount is explicit
                    # so an estate-wide automount=false sweep reads a deliberate value.
                    **workload.pod_shell(
                        "homelab-best-effort",
                        service_account="homepage",
                        automount=True,
                    ),
                    "initContainers": [seed_config],
                    **placement(),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "homepage-config",
                            "secret": {"secretName": "homepage-config"},
                        },
                        # Memory, so the seeded config stays off the node's disk.
                        {
                            "name": "homepage-config-live",
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        {"name": "homepage-tmp", "emptyDir": {}},
                        {
                            "name": "homepage-icons",
                            "configMap": {"name": "homepage-icons"},
                        },
                    ],
                },
            },
        },
    }
