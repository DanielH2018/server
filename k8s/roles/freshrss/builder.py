"""freshrss's manifests: FreshRSS, the nginx feed cache in front of its feeds, and its routes."""

import json

from renderer.builders import edge, workload
from renderer.builders.payload import (
    opaque_secret,
    payload,
    role_file,
    role_scripts,
)
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import entry_port

APP_WWW = "freshrss-app-www"
RUN = "freshrss-run"
TMP = "freshrss-tmp"
N8N_FEEDS = "freshrss-n8n-feeds"
# The image's abc uid and gid. On a read-only root the LSIO init skips the PUID/PGID usermod,
# so abc keeps them, and init-freshrss-config re-owns all of /config to abc.
ABC_ID = 911


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": configmaps(ctx),
        "deployment-feed-cache.yaml": [feed_cache_deployment(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": [
            *edge.default_ingressroutes(ctx),
            edge.monitoring_route(ctx, "/api/greader.php", [ctx["k3s_pod_cidr"]]),
        ],
        "networkpolicy.yaml": [
            edge.egress(
                ctx,
                "freshrss",
                [
                    edge.app_rule("freshrss-feed-cache", 80),
                    # The Karakeep button posts from FreshRSS's PHP.
                    edge.app_rule("karakeep", entry_port(ctx["services"], "karakeep")),
                ],
            )
        ],
        "secret-n8n-feeds.yaml": [n8n_feeds_secret(ctx)],
        "service.yaml": [edge.default_service(ctx), feed_cache_service(ctx)],
    }


def configmaps(ctx: Context) -> list[Manifest]:
    namespace = ctx["k8s_namespace"]
    app_config = json.dumps(ctx["freshrss_k8s_app_config"], sort_keys=True)
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "freshrss-feed-cache", "namespace": namespace},
            "data": {
                "default.conf": role_file(ctx, "files/nginx-feed-cache.conf") + "\n"
            },
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": "freshrss-config-check", "namespace": namespace},
            "data": {
                **role_scripts(ctx, "files/config_check.py"),
                "app-config.json": app_config + "\n",
            },
        },
    ]


def n8n_feeds_secret(ctx: Context) -> Manifest:
    """The nginx location for the n8n feeds. A Secret, because it holds their webhook IDs."""
    port = next(s["port"] for s in ctx["services"] if s["name"] == "n8n")
    conf = payload({**ctx, "n8n_port": port}, "config/n8n-feeds.conf.j2")
    return opaque_secret(ctx, N8N_FEEDS, {"n8n-feeds.conf": conf + "\n"})


def feed_cache_service(ctx: Context) -> Manifest:
    # THE NAME IS LOAD-BEARING. FreshRSS stores subscription URLs in its database as
    # `http://feed-cache.homelab.svc.cluster.local/...`, and its internal-host allowlist
    # names the same host. Renaming the Service breaks both, and FreshRSS reports an
    # ordinary fetch failure. `edge.service` does not fit, because the Service is
    # `feed-cache` and the pod label is `freshrss-feed-cache`.
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "feed-cache", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"app": "freshrss-feed-cache"},
            "ports": [{"port": 80, "targetPort": 80}],
        },
    }


def feed_cache_deployment(ctx: Context) -> Manifest:
    health = {"path": "/health", "port": 80}
    container = {
        "name": "nginx",
        "image": ctx["freshrss_k8s_cache_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": 80}],
        # Read-only rootfs: nginx writes only its pidfile, and the cache is its own volume.
        # NET_BIND_SERVICE is for :80, and SETUID, SETGID and CHOWN are for the workers.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "NET_BIND_SERVICE"]
        ),
        "volumeMounts": [
            {
                "name": "feed-cache-nginx-conf",
                "mountPath": "/etc/nginx/conf.d",
                "readOnly": True,
            },
            {
                "name": N8N_FEEDS,
                "mountPath": "/etc/nginx/feed-routes",
                "readOnly": True,
            },
            {"name": "feed-cache-nginx-cache", "mountPath": "/var/cache/nginx"},
            {"name": "feed-cache-nginx-run", "mountPath": "/var/run"},
            {"name": "feed-cache-nginx-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["freshrss_k8s_cache_cpu_limit"],
            mem_limit=ctx["freshrss_k8s_cache_mem_limit"],
            cpu_request=ctx["freshrss_k8s_cache_cpu_request"],
            mem_request=ctx["freshrss_k8s_cache_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "freshrss-feed-cache", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("RollingUpdate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "freshrss-feed-cache"}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": "freshrss-feed-cache",
                        "netpol-baseline": "enforced",
                    }
                },
                "spec": {
                    **workload.pod_shell("homelab-standard"),
                    **workload.node_affinity_preference("daniel-server"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "feed-cache-nginx-conf",
                            "configMap": {"name": "freshrss-feed-cache"},
                        },
                        {"name": N8N_FEEDS, "secret": {"secretName": N8N_FEEDS}},
                        # An emptyDir and not a claim, on purpose: this is an HTTP cache in
                        # front of one upstream. It refills itself, and a claim would spend
                        # Longhorn capacity on bytes that regenerate.
                        {"name": "feed-cache-nginx-cache", "emptyDir": {}},
                        {"name": "feed-cache-nginx-run", "emptyDir": {}},
                        {"name": "feed-cache-nginx-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    root = {"path": "/", "port": port}
    # Log-only: compares the settings on the volume with freshrss_k8s_app_config and always
    # exits 0. Read it with `kubectl logs deploy/freshrss -c config-check`.
    config_check = {
        "name": "config-check",
        "image": ctx["k8s_python_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["python3", "/snapshot/config_check.py"],
        "env": [{"name": "PYTHONDONTWRITEBYTECODE", "value": "1"}],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=ABC_ID, run_as_group=ABC_ID
        ),
        "volumeMounts": [
            {"name": "freshrss-config", "mountPath": "/config", "readOnly": True},
            {
                "name": "freshrss-config-check",
                "mountPath": "/snapshot",
                "readOnly": True,
            },
        ],
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    container = {
        "name": "freshrss",
        "image": ctx["freshrss_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set plus NET_BIND_SERVICE for :80. KILL lets root's s6 signal abc:
        # without it the pod runs out its whole grace, and a host shutdown cuts off its volume.
        "securityContext": workload.hardened_security_context(
            add=[
                "CHOWN",
                "SETUID",
                "SETGID",
                "FOWNER",
                "DAC_OVERRIDE",
                "KILL",
                "NET_BIND_SERVICE",
            ],
        ),
        "env": [
            # Kept for TZ; on a read-only root the init ignores PUID and PGID.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
        ],
        "volumeMounts": [
            {"name": "freshrss-config", "mountPath": "/config"},
            # init-freshrss-config swaps /app/www/data and /app/www/extensions for symlinks
            # into /config, so /app/www is a copy of the image's tree that it can write.
            {"name": APP_WWW, "mountPath": "/app/www"},
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
            # FreshRSS's favicon and content cache, fetched again on demand.
            {
                "name": "freshrss-app-cache",
                "mountPath": "/config/www/freshrss/data/cache",
            },
        ],
        "readinessProbe": {
            "httpGet": root,
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": root,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["freshrss_k8s_cpu_limit"],
            mem_limit=ctx["freshrss_k8s_mem_limit"],
            cpu_request=ctx["freshrss_k8s_cpu_request"],
            mem_request=ctx["freshrss_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "freshrss", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # A ReadWriteOnce claim: a rolling update would deadlock, the new pod waiting
            # for a volume the old one holds.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "freshrss"}},
            "template": {
                "metadata": {
                    "labels": {"app": "freshrss", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # No fsGroup: this LSIO image chowns /config to abc on startup.
                    **workload.pod_shell("homelab-standard"),
                    **workload.node_affinity_preference("daniel-server"),
                    "initContainers": [
                        workload.seed_from_image_init(
                            ctx,
                            "seed-app-www",
                            ctx["freshrss_k8s_image"],
                            {APP_WWW: "/app/www"},
                        ),
                        config_check,
                    ],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "freshrss-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["freshrss_k8s_claim"]
                            },
                        },
                        {"name": "freshrss-app-cache", "emptyDir": {}},
                        {"name": APP_WWW, "emptyDir": {}},
                        # Memory because s6 expects a tmpfs at /run; it counts against the
                        # memory limit. kubelet makes it root-owned, which keeps the LSIO init
                        # out of its non-root mode.
                        {
                            "name": RUN,
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        # nginx's temp paths, PHP's sessions and the cron refresh's log.
                        {"name": TMP, "emptyDir": {}},
                        {
                            "name": "freshrss-config-check",
                            "configMap": {"name": "freshrss-config-check"},
                        },
                    ],
                },
            },
        },
    }
