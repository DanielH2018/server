"""qui's manifests: one Deployment behind the default Service and routes, and its outbound policy."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import entry_port, metrics_port

# Each connection is in qui's database. Every app also lists qui in its `netpol_from`.
CONNECTED_APPS = ("qbittorrent", "sonarr", "radarr", "prowlarr")


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "networkpolicy.yaml": [outbound(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def outbound(ctx: Context) -> Manifest:
    """The connected apps, the internet, and Authelia by its LAN name for the OIDC sign-in."""
    apps = [
        edge.app_rule(app, entry_port(ctx["services"], app)) for app in CONNECTED_APPS
    ]
    return edge.egress(ctx, "qui", [*apps, edge.lan_route_rule()])


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    metrics = metrics_port(ctx["services"], "qui")
    uid = ctx["qui_k8s_uid"]
    mem_mib = ctx["qui_k8s_mem_limit_mib"]
    domain = ctx["domain"]
    container = {
        "name": "qui",
        "image": ctx["qui_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": port},
            {"name": "metrics", "containerPort": metrics},
        ],
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            # Upstream's rule: the limit less 10%, or less 64 MiB when 10% is smaller.
            {
                "name": "GOMEMLIMIT",
                "value": f"{min(mem_mib * 9 // 10, mem_mib - 64)}MiB",
            },
            {"name": "QUI__LOG_LEVEL", "value": "INFO"},
            # Every route here is HTTPS, so the cookie never needs plain HTTP.
            {"name": "QUI__SESSION_COOKIE_SECURE", "value": "true"},
            # The image pin is the version; Renovate moves it.
            {"name": "QUI__CHECK_FOR_UPDATES", "value": "false"},
            {"name": "QUI__DISABLE_SELF_UPDATE", "value": "true"},
            # qui has no Mullvad tunnel, so a favicon fetch would reach each tracker from the
            # home address that qBittorrent's tunnel hides.
            {"name": "QUI__TRACKER_ICONS_FETCH_ENABLED", "value": "false"},
            # DECIDED: no basic auth on the metrics port. qui takes only plaintext
            # user:password pairs; the homelab baseline NetworkPolicy admits Prometheus,
            # Traefik and the nodes, and no IngressRoute routes to this port.
            {"name": "QUI__METRICS_ENABLED", "value": "true"},
            # The default 127.0.0.1 is unreachable from Prometheus.
            {"name": "QUI__METRICS_HOST", "value": "0.0.0.0"},
            {"name": "QUI__METRICS_PORT", "value": str(metrics)},
            # DECIDED: qui keeps its own login behind Authelia. Auth-disabled mode would admit any
            # address in QUI__AUTH_DISABLED_ALLOWED_CIDRS, and Traefik's changing pod address
            # means the whole pod CIDR. The password form is the way in off the LAN.
            {"name": "QUI__OIDC_ENABLED", "value": "true"},
            # Authelia derives its issuer from the request host, and the `qui` client
            # registers only the LAN callback, so the issuer and the redirect both use LAN
            # names.
            {"name": "QUI__OIDC_ISSUER", "value": f"https://auth.local.{domain}"},
            {
                "name": "QUI__OIDC_REDIRECT_URL",
                "value": f"https://qui.local.{domain}/api/auth/oidc/callback",
            },
            {"name": "QUI__OIDC_CLIENT_ID", "value": "qui"},
            workload.secret_env("QUI__OIDC_CLIENT_SECRET", "qui-oidc", "client_secret"),
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "qui-config", "mountPath": "/config"},
            {"name": "qui-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/healthz/readiness", "port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
            "timeoutSeconds": 3,
        },
        "livenessProbe": {
            "httpGet": {"path": "/healthz/liveness", "port": port},
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
            "timeoutSeconds": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["qui_k8s_cpu_limit"],
            mem_limit=f"{mem_mib}Mi",
            cpu_request=ctx["qui_k8s_cpu_request"],
            mem_request=ctx["qui_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "qui", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # The config claim is ReadWriteOnce: a rolling update deadlocks waiting for a
            # volume the old pod has not released.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "qui"}},
            "template": {
                "metadata": {"labels": {"app": "qui", "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    # daniel-server has the memory headroom daniel-box lacks, and qui mounts
                    # no media-data, so nothing pins it to daniel-box.
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "qui-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["qui_k8s_claim"]
                            },
                        },
                        {"name": "qui-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
