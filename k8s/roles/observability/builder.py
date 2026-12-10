"""observability's manifests: the metrics plane, the Claude Code telemetry stack and their doors.

Every pod template but Prometheus's and Alertmanager's is tier 4, `homelab-best-effort`;
`DECIDED: observability tiers` in this role's CLAUDE.md names the two tier-1 exceptions.
"""

import hashlib
import json
import textwrap
from collections.abc import Sequence

from renderer.builders import edge, workload
from renderer.builders.payload import payload, public_payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.builders.route_copies import origin_pull_ca_secret, route_copies
from renderer.template_filters.grafana_dashboards import grafana_deploy_annotated

RBAC = "rbac.authorization.k8s.io"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    namespace = ctx["k8s_observability_namespace"]
    entry = ctx["container_item"]
    return {
        # Named to sort first: every other object is namespaced.
        "00-namespace.yaml": namespace_objects(ctx),
        "alertmanager-read-ingressroute.yaml": [alertmanager_read_route(ctx)],
        "alertmanager-secret.yaml": [alertmanager_secret(ctx)],
        "alertmanager.yaml": alertmanager(ctx),
        "collector.yaml": collector(ctx),
        "grafana-dashboards.yaml": dashboards(ctx),
        "grafana-warehouse-datasource-secret.yaml": [warehouse_datasource(ctx)],
        "grafana.yaml": grafana(ctx),
        # The Service is `grafana`, not the entry's `observability`.
        "ingressroute.yaml": edge.ingressroutes(
            ctx,
            "grafana",
            entry["hostname"],
            entry["port"],
            namespace,
            public=ctx["k8s_public_route"],
        ),
        "kube-state-metrics.yaml": kube_state_metrics(ctx),
        "loki.yaml": loki(ctx),
        "middlewares.yaml": route_copies(ctx, namespace, public=True),
        "origin-pull-secret.yaml": [origin_pull_ca_secret(ctx, namespace)],
        "prometheus-ingressroute.yaml": [prometheus_route(ctx)],
        "prometheus-rules.yaml": [prometheus_rules(ctx)],
        "prometheus.yaml": prometheus(ctx),
        "tempo.yaml": tempo(ctx),
    }


def _metadata(ctx: Context, name: str) -> Manifest:
    return {"name": name, "namespace": ctx["k8s_observability_namespace"]}


def _config(ctx: Context, template: str) -> str:
    return public_payload(ctx, f"config/{template}").rstrip("\n") + "\n"


def _configmap(ctx: Context, name: str, data: dict[str, str]) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": _metadata(ctx, name),
        "data": data,
    }


def _block(text: str) -> str:
    """`text` as the body of a `|` block scalar under a ConfigMap `data` key."""
    return textwrap.indent(text, "    ")


def _checksum(body: str) -> Manifest:
    """The pod template annotation that rolls one workload when its own ConfigMap changes.

    The role sets `manifests_rollout: ''`, so without it a config edit reaches the ConfigMap
    and never the pod. See this role's CLAUDE.md, `## One config change, one restart`.

    Args:
        body: The ConfigMap's `data` as YAML text: each key's `_block`, under its own key
            line when the ConfigMap holds more than one key.
    """
    return {"checksum/config": hashlib.sha1(body.encode()).hexdigest()}


def _workload(
    ctx: Context,
    kind: str,
    name: str,
    pod: Manifest,
    strategy: str | None = None,
    annotations: Manifest | None = None,
) -> Manifest:
    """A single-replica Deployment, or a DaemonSet when `strategy` is None."""
    return {
        "apiVersion": "apps/v1",
        "kind": kind,
        "metadata": _metadata(ctx, name),
        "spec": {
            **({**workload.spec_shell(strategy), "replicas": 1} if strategy else {}),
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {
                    **({"annotations": annotations} if annotations else {}),
                    "labels": {"app": name, "netpol-baseline": "enforced"},
                },
                "spec": pod,
            },
        },
    }


def _probe(
    path: str, port: int | str, delay: int, period: int, **more: int
) -> Manifest:
    return {
        "httpGet": {"path": path, "port": port},
        "initialDelaySeconds": delay,
        "periodSeconds": period,
        **more,
    }


def _pinned_service(
    ctx: Context, name: str, cluster_ip: str, ports: Sequence[int | tuple[str, int]]
) -> Manifest:
    """A Service on a pinned ClusterIP, which host-side query tools carry as a constant."""
    named = [("http", port) if isinstance(port, int) else port for port in ports]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": _metadata(ctx, name),
        "spec": {
            "clusterIP": cluster_ip,
            "selector": {"app": name},
            "ports": [
                {"name": port_name, "port": port, "targetPort": port}
                for port_name, port in named
            ],
        },
    }


def _rbac(ctx: Context, name: str, rules: list[Manifest]) -> list[Manifest]:
    """A ServiceAccount whose token mounts, and its cluster-wide read grant."""
    namespace = ctx["k8s_observability_namespace"]
    return [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": _metadata(ctx, name),
            "automountServiceAccountToken": True,
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRole",
            "metadata": {"name": name},
            "rules": rules,
        },
        {
            "apiVersion": f"{RBAC}/v1",
            "kind": "ClusterRoleBinding",
            "metadata": {"name": name},
            "roleRef": {"apiGroup": RBAC, "kind": "ClusterRole", "name": name},
            "subjects": [
                {"kind": "ServiceAccount", "name": name, "namespace": namespace}
            ],
        },
    ]


def _lan_door(ctx: Context, name: str, match: str, service: str, port: int) -> Manifest:
    """A `.local.` route with no Authelia, which ignores `k8s_public_route`.

    Args:
        ctx: The role's render context.
        name: The route's name.
        match: The whole rule. It names its clients as OR'd `ClientIP` matchers: the
            multi-argument form fails rule parsing and the router vanishes.
        service: The Service the route reaches.
        port: The Service port.
    """
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": _metadata(ctx, name),
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": match,
                    "middlewares": [{"name": "rate-limit"}],
                    "services": [{"name": service, "port": port}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }


def namespace_objects(ctx: Context) -> list[Manifest]:
    """The namespace, and the default requests and limits of a container that sets none.

    The Pod Security Admission labels warn and audit only: four workloads here publish a
    loopback hostPort, so `enforce: baseline` would refuse loki, tempo, prometheus and the
    collector. `k8s_psa_labels` and `k8s_default_limitrange` in k8s/vars.yml hold the rest.
    """
    name = ctx["k8s_observability_namespace"]
    labels, limits = ctx["k8s_psa_labels"], ctx["k8s_default_limitrange"]
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": name,
            **({"labels": dict(sorted(labels.items()))} if labels else {}),
        },
    }
    if not limits:
        return [namespace]
    limit_range = {
        "apiVersion": "v1",
        "kind": "LimitRange",
        "metadata": {"name": "default-container-limits", "namespace": name},
        "spec": {
            "limits": [
                {
                    "type": "Container",
                    "defaultRequest": dict(sorted(limits["defaultRequest"].items())),
                    "default": dict(sorted(limits["default"].items())),
                }
            ]
        },
    }
    return [namespace, limit_range]


def prometheus_route(ctx: Context) -> Manifest:
    """The LAN door onto Prometheus's query API, with no authentication.

    Only `/api/v1/query*` and `/api/v1/targets` are admitted. The /31s are the nodes'
    flannel.1 and cni0 addresses, which a host query to the VIP is SNATed to; pods are .2
    and up, so pods and WireGuard peers are excluded.

    There is no remote-write door. Remote-write is an unauthenticated append to a TSDB that
    monitor-bridge alerts from, so a door onto it with no live sender is pure surface. A
    `ClientIP` guard on one would hold only because Traefik matches the TCP peer address and
    its Service is `externalTrafficPolicy: Local`. It would also need no rate limit, or a
    sender replaying a backlog would take 429s and drop samples.
    """
    clients = " || ".join(
        f"ClientIP(`{cidr}`)"
        for cidr in [ctx["lan_subnet"], "10.42.0.0/31", "10.42.1.0/31"]
    )
    return _lan_door(
        ctx,
        "prometheus-monitoring",
        f"Host(`prometheus.local.{ctx['domain']}`) && (PathPrefix(`/api/v1/query`) || "
        f"PathPrefix(`/api/v1/targets`)) && ({clients})",
        "prometheus",
        9090,
    )


def alertmanager_read_route(ctx: Context) -> Manifest:
    """The one door that lets `probe.py` read Alertmanager's silences and inhibitions.

    Prometheus's `ALERTS` series shows neither, and monitor-bridge's gates live in
    Alertmanager `inhibit_rules`, so without this door an inhibited alert is invisible to
    every host tool. The design is answer 2 of
    docs/archive/monitoring/alertmanager-ui-and-readers.md, which accepts the
    unauthenticated LAN read. The door is narrow on purpose:

    1. `Method(GET)`. Every write in Alertmanager's /api/v2 is a POST or a DELETE, so a
       write matches no router and Traefik answers 404.
    2. Two prefixes: /api/v2/alerts, which carries each alert's `status.silencedBy` and
       `status.inhibitedBy`, and /api/v2/silences. Those are the only paths
       scripts/diagnostics/probe_lib/alertmanager_api.py fetches. The first prefix also
       admits /api/v2/alerts/groups, which is a read too.
    3. The clients are the LAN plus the four node addresses a host process arrives as: its
       node's cni0 gateway when the traefik pod is local, and its flannel.1 address when
       the pod is on the other node. Pods and WireGuard peers are excluded.

    This is the host's only router. The silence-capable UI is Karma (k8s/roles/karma), which
    reaches Alertmanager in-cluster. tests/k8s/edge/test_alertmanager_read_route.py is the
    guard.
    """
    clients = " || ".join(
        f"ClientIP(`{cidr}`)"
        for cidr in [
            ctx["lan_subnet"],
            *ctx["k3s_cni0_gateways"],
            *ctx["k3s_flannel_node_ips"],
        ]
    )
    return _lan_door(
        ctx,
        "alertmanager-read",
        f"Host(`alertmanager.local.{ctx['domain']}`) && Method(`GET`) && "
        f"(PathPrefix(`/api/v2/alerts`) || PathPrefix(`/api/v2/silences`)) && ({clients})",
        "alertmanager",
        9093,
    )


def alertmanager_secret(ctx: Context) -> Manifest:
    """Alertmanager's whole config, a Secret because `alertmanager.yml` carries `email`.

    The three credentials sit beside it and are read through `*_file` fields, so the offline
    validator's `STUB` works, where a webhook URL of `STUB` would fail parsing.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(ctx, "alertmanager-config"),
        "type": "Opaque",
        "stringData": {
            "alertmanager.yml": payload(ctx, "config/alertmanager.yml.j2"),
            "homelab.tmpl": role_file(ctx, "files/alertmanager/homelab.tmpl") + "\n",
            "discord-webhook-url": ctx["monitor_discord_webhook_url"],
            "smtp-password": ctx["smtp_notify_app_password"],
            "watchdog-url": f"https://hc-ping.com/{ctx['healthchecks_ping_key']}"
            "/alertmanager-watchdog",
        },
    }


def alertmanager(ctx: Context) -> list[Manifest]:
    """Alertmanager, which routes Prometheus's alerts, and its Service.

    The receivers are Discord, email, a blackhole for shadow alerts, and the Healthchecks.io
    check that watches it from outside. The design is the M1 slice plan,
    docs/archive/monitoring/m1-alertmanager.md. Prometheus sends alerts to the Service and
    scrapes `alertmanager_*` from the same port, and Karma reads and silences through it.
    """
    container = {
        "name": "alertmanager",
        "image": ctx["observability_k8s_alertmanager_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(non_root=True),
        "args": [
            "--config.file=/etc/alertmanager/alertmanager.yml",
            "--storage.path=/alertmanager",
            "--cluster.listen-address=",
        ],
        "ports": [{"name": "http", "containerPort": 9093}],
        "volumeMounts": [
            # The config names its template as the relative `homelab.tmpl`: the Secret's
            # keys mount side by side.
            {
                "name": "alertmanager-config",
                "mountPath": "/etc/alertmanager",
                "readOnly": True,
            },
            {"name": "alertmanager-data", "mountPath": "/alertmanager"},
        ],
        "readinessProbe": _probe("/-/ready", 9093, 5, 10),
        "livenessProbe": _probe(
            "/-/healthy", 9093, 15, 30, timeoutSeconds=5, failureThreshold=6
        ),
        # The requests are an estimate: raise the request if
        # max_over_time(container_memory_working_set_bytes{namespace="observability",
        # container="alertmanager"}[7d]) peaks above it.
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="128Mi", cpu_request="10m", mem_request="64Mi"
        ),
    }
    pod = {
        # Tier 1: Alertmanager is the paging path. The image runs as `nobody` and a fresh
        # Longhorn volume's root is owned by root, so without the fsGroup it cannot write
        # its silences or its notification log.
        **workload.pod_shell(
            "homelab-critical", run_as_user=65534, run_as_group=65534, fs_group=65534
        ),
        "containers": [container],
        "volumes": [
            # 0444: alertmanager runs as nobody, and a Secret volume's files are root-owned.
            {
                "name": "alertmanager-config",
                "secret": {"secretName": "alertmanager-config", "defaultMode": 0o444},
            },
            {
                "name": "alertmanager-data",
                "persistentVolumeClaim": {"claimName": "alertmanager-data"},
            },
        ],
    }
    return [
        # Recreate: an RWO claim on one node leaves a rolling update's new pod Pending.
        _workload(ctx, "Deployment", "alertmanager", pod, strategy="Recreate"),
        edge.service(
            ctx,
            "alertmanager",
            9093,
            port_name="http",
            namespace=ctx["k8s_observability_namespace"],
        ),
    ]


def collector(ctx: Context) -> list[Manifest]:
    """The OTLP collector's config, its DaemonSet and its scrape Service.

    A DaemonSet: every node carries its own loopback OTLP listener, so a host's Claude Code
    always exports to 127.0.0.1:4317 locally. A DaemonSet update deletes then creates per
    node, so the hostPort cannot deadlock a rollout.
    """
    config = _config(ctx, "otel-collector.yaml.j2")
    port = ctx["observability_otlp_port"]
    container = {
        "name": "otel-collector",
        "image": ctx["observability_k8s_collector_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": ["--config=/conf/config.yaml"],
        "env": [
            {
                "name": "NODE_NAME",
                "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
            }
        ],
        # `runAsNonRoot` alone pins no uid, and the kubelet refuses an image that names
        # its user.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=10001
        ),
        "ports": [
            # Without the hostIP the port binds 0.0.0.0, which exposes prompts to the LAN.
            {
                "name": "otlp-grpc",
                "containerPort": port,
                "hostPort": port,
                "hostIP": ctx["observability_otlp_host_ip"],
            },
            {"name": "prom-export", "containerPort": 8889},
            {"name": "self-metrics", "containerPort": 8888},
            {"name": "health", "containerPort": 13133},
        ],
        # A wedged collector keeps its hostPort bound and blackholes telemetry silently.
        "readinessProbe": _probe("/", "health", 5, 10),
        "livenessProbe": _probe("/", "health", 15, 30),
        "volumeMounts": [{"name": "otel-collector-config", "mountPath": "/conf"}],
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="512Mi", cpu_request="50m", mem_request="64Mi"
        ),
    }
    pod = {
        **workload.pod_shell("homelab-best-effort"),
        "containers": [container],
        "volumes": [
            {
                "name": "otel-collector-config",
                "configMap": {"name": "otel-collector-config"},
            }
        ],
    }
    return [
        _configmap(ctx, "otel-collector-config", {"config.yaml": config}),
        _workload(
            ctx,
            "DaemonSet",
            "otel-collector",
            pod,
            annotations=_checksum(_block(config)),
        ),
        edge.service(
            ctx,
            "otel-collector",
            8889,
            port_name="prom-export",
            extra_ports=[{"name": "self-metrics", "port": 8888}],
            namespace=ctx["k8s_observability_namespace"],
        ),
    ]


def _store(
    ctx: Context,
    name: str,
    config_key: str,
    data_path: str,
    port: int,
    extra_ports: Sequence[tuple[str, int]] = (),
) -> list[Manifest]:
    """Loki or Tempo: its config, its Deployment on a claim and its pinned Service.

    Both run as uid 10001, and the kubelet applies the fsGroup to the volume at mount time,
    so no init container chowns it. Tempo's otlp-grpc port takes no hostPort: two hostPorts
    on one number wedge a pod in Pending.
    """
    config = _config(ctx, f"{name}.yaml.j2")
    ready = "/ready"
    container = {
        "name": name,
        "image": ctx[f"observability_k8s_{name}_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [f"-config.file=/etc/{name}/{config_key}"],
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only", non_root=True
        ),
        "ports": [
            {
                "name": "http",
                "containerPort": port,
                "hostPort": port,
                "hostIP": ctx["observability_query_host_ip"],
            },
            *(
                {"name": port_name, "containerPort": number}
                for port_name, number in extra_ports
            ),
        ],
        "volumeMounts": [
            {"name": f"{name}-config", "mountPath": f"/etc/{name}"},
            {"name": f"{name}-data", "mountPath": data_path},
        ],
        "readinessProbe": _probe(ready, port, 20, 10),
        "livenessProbe": _probe(
            ready, port, 30, 30, timeoutSeconds=5, failureThreshold=6
        ),
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="1Gi", cpu_request="50m", mem_request="128Mi"
        ),
    }
    pod = {
        **workload.pod_shell(
            "homelab-best-effort", run_as_user=10001, run_as_group=10001, fs_group=10001
        ),
        "containers": [container],
        "volumes": [
            {"name": f"{name}-config", "configMap": {"name": f"{name}-config"}},
            {
                "name": f"{name}-data",
                "persistentVolumeClaim": {"claimName": f"{name}-data"},
            },
        ],
    }
    return [
        _configmap(ctx, f"{name}-config", {config_key: config}),
        # Recreate: an RWO claim on one node leaves a rolling update's new pod Pending.
        _workload(
            ctx,
            "Deployment",
            name,
            pod,
            strategy="Recreate",
            annotations=_checksum(_block(config)),
        ),
        _pinned_service(
            ctx, name, ctx[f"observability_{name}_cluster_ip"], [port, *extra_ports]
        ),
    ]


def loki(ctx: Context) -> list[Manifest]:
    return _store(ctx, "loki", "loki.yaml", "/loki", 3100)


def tempo(ctx: Context) -> list[Manifest]:
    return _store(
        ctx, "tempo", "config.yaml", "/var/tempo", 3200, [("otlp-grpc", 4317)]
    )


def dashboards(ctx: Context) -> list[Manifest]:
    """Grafana's dashboards, one ConfigMap per `observability_dashboard_folders` entry.

    Each holds its folder's boards under their file names, and `grafana` mounts it at
    /var/lib/grafana/dashboards/homelab/<folder>. One ConfigMap per folder, because an
    object caps at 1 MiB and the Infrastructure folder alone is about 600 KB.
    tests/services/dashboards/test_dashboard_configmaps.py holds every one under the cap.

    Each board passes through `grafana_deploy_annotated`, which adds the two
    deploy-annotation queries and writes the JSON with sorted keys, so an unchanged board
    renders the same bytes.

    Flux applies these server-side, which writes no `last-applied-configuration` annotation.
    A client-side apply would copy each object into one capped at 262144 bytes.
    """
    return [
        _configmap(
            ctx,
            f"grafana-dashboards-{folder.lower()}",
            {
                board: grafana_deploy_annotated(
                    role_file(ctx, f"files/dashboards/{folder}/{board}"),
                    ctx["observability_loki_homelab_uid"],
                    ctx["observability_deploy_annotation_expr"],
                    ctx["observability_flux_deploy_annotation_expr"],
                )
                for board in boards
            },
        )
        for folder, boards in sorted(ctx["observability_dashboard_folders"].items())
    ]


def warehouse_datasource(ctx: Context) -> Manifest:
    """Grafana's read-only view of Airflow's warehouse database.

    A provisioning file in a Secret, not in the `grafana-provisioning` ConfigMap, because it
    carries the reader's password. Grafana's projected datasources volume mounts it beside
    `datasources.yaml`. `warehouse_reader` holds SELECT on the warehouse's source schemas
    and nothing else (k8s/roles/airflow/builder.py:WAREHOUSE_INIT), and
    `airflow-postgres-callers` admits Grafana on 5432
    (k8s/roles/airflow/builder.py:postgres_networkpolicy).
    """
    template = "config/grafana-warehouse-datasource.yaml.j2"
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": _metadata(ctx, "grafana-warehouse-datasource"),
        "type": "Opaque",
        "stringData": {"warehouse.yaml": payload(ctx, template)},
    }


def grafana(ctx: Context) -> list[Manifest]:
    """Grafana's provisioning ConfigMap, its Deployment and its Service."""
    domain = ctx["domain"]
    datasources = _config(ctx, "grafana-datasources.yaml.j2")
    providers = _config(ctx, "grafana-dashboards.yaml.j2")
    folders = list(ctx["observability_dashboard_folders"])
    image = {
        "image": ctx["observability_k8s_grafana_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only", non_root=True
        ),
    }

    def env(name: str, value: str) -> Manifest:
        return {"name": name, "value": value}

    def secret_env(name: str, key: str) -> Manifest:
        return {
            "name": name,
            "valueFrom": {"secretKeyRef": {"name": "grafana-admin", "key": key}},
        }

    def oauth(name: str, value: str) -> Manifest:
        return env(f"GF_AUTH_GENERIC_OAUTH_{name}", value)

    admin_password = secret_env("GF_SECURITY_ADMIN_PASSWORD", "password")
    data = {"name": "grafana-data", "mountPath": "/var/lib/grafana"}
    # Writes the SOPS admin password into Grafana's database before the server starts.
    # GF_SECURITY_ADMIN_PASSWORD is read only when Grafana initialises a new database, so
    # without this a rotated grafana_admin_password rolls the pod and the admin login keeps
    # the old one. `reset-admin-password` writes the database directly and needs no
    # knowledge of the current password. A rotation reaches it through `checksum/restart`,
    # which moves with the Secret, and every other start writes the same value again.
    #
    # No server runs beside it: grafana is Recreate, so the old pod is gone before this
    # init runs, and the CLI's own `Migrate` pass has the SQLite file to itself. On an
    # empty data directory it creates the database and the admin user, so a fresh claim
    # boots too. The password goes in on stdin, so it never appears in the process list.
    #
    # DECIDED: a failed reset blocks Grafana's start, with no `|| true`. Swallowing the
    # exit would let Grafana serve with a stale admin password and say nothing, which is
    # the silent divergence this initContainer exists to remove. The CLI's inputs are the
    # image, the Secret and the database. A change to the first two rolls the pod in a
    # deploy, so a failure shows up at that deploy's rollout wait, not at a later eviction.
    # Grafana is not the paging path: Alertmanager pages without it. Not-ready dashboards
    # are therefore an outage the operator sees, and that is the trade taken over a login
    # that quietly stops working.
    reset = {
        "name": "admin-password",
        **image,
        "command": [
            "sh",
            "-c",
            'printf %s "$GF_SECURITY_ADMIN_PASSWORD" | '
            "grafana cli admin reset-admin-password --password-from-stdin",
        ],
        "env": [admin_password],
        "volumeMounts": [data],
        "resources": workload.container_resources(
            cpu_limit="500m", mem_limit="512Mi", cpu_request="50m", mem_request="128Mi"
        ),
    }
    container = {
        "name": "grafana",
        **image,
        "env": [
            admin_password,
            # Authelia authenticates every request that reaches the route, but the login
            # page stays on: a Grafana with anonymous admin would be open to anything that
            # reaches it in-cluster.
            env("GF_USERS_ALLOW_SIGN_UP", "false"),
            # root_url alone sets the OAuth callback, so only one route, the LAN name, can
            # carry an OIDC login.
            env("GF_SERVER_ROOT_URL", f"https://grafana.local.{domain}/"),
            oauth("ENABLED", "true"),
            oauth("NAME", "Authelia"),
            oauth("CLIENT_ID", "grafana"),
            secret_env("GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET", "oidc_client_secret"),
            # `role_attribute_path` reads `groups`. Without the scope every user lands
            # Viewer, with no error.
            oauth("SCOPES", "openid profile email groups"),
            # Authelia derives its issuer from the request host, so all three URLs use the
            # LAN portal name.
            oauth("AUTH_URL", f"https://auth.local.{domain}/api/oidc/authorization"),
            oauth("TOKEN_URL", f"https://auth.local.{domain}/api/oidc/token"),
            oauth("API_URL", f"https://auth.local.{domain}/api/oidc/userinfo"),
            # Pairs with `require_pkce: true` on the Authelia client, or authorize is
            # rejected.
            oauth("USE_PKCE", "true"),
            oauth("LOGIN_ATTRIBUTE_PATH", "preferred_username"),
            # Authelia's `admins` maps to Admin and everyone else to Viewer, so a group
            # change cannot lock anyone out.
            oauth(
                "ROLE_ATTRIBUTE_PATH",
                "contains(groups[*], 'admins') && 'Admin' || 'Viewer'",
            ),
            # GF_AUTH_DISABLE_LOGIN_FORM and auto-login are absent on purpose. The public
            # route cannot complete OAuth while root_url names the LAN host, so the form
            # is its way in and the break-glass path.
            env("GF_ANALYTICS_REPORTING_ENABLED", "false"),
            env("GF_ANALYTICS_CHECK_FOR_UPDATES", "false"),
        ],
        "ports": [{"name": "http", "containerPort": 3000}],
        "volumeMounts": [
            {
                "name": "grafana-provisioning-datasources",
                "mountPath": "/etc/grafana/provisioning/datasources",
            },
            {
                "name": "grafana-provisioning-dashboards",
                "mountPath": "/etc/grafana/provisioning/dashboards",
            },
            # The provisioner reads a changed board ConfigMap in place, so none carries a
            # checksum.
            *(
                {
                    "name": f"dashboards-{folder.lower()}",
                    "mountPath": f"/var/lib/grafana/dashboards/homelab/{folder}",
                }
                for folder in folders
            ),
            data,
        ],
        "readinessProbe": _probe("/api/health", 3000, 20, 10),
        "livenessProbe": _probe(
            "/api/health", 3000, 30, 30, timeoutSeconds=5, failureThreshold=6
        ),
        # 2Gi: a browser opening four dashboards OOMKills at 512Mi and at 1Gi, exit 137
        # with a clean log.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="2Gi", cpu_request="50m", mem_request="576Mi"
        ),
    }

    def item(key: str) -> list[Manifest]:
        return [{"key": key, "path": key}]

    pod = {
        **workload.pod_shell(
            "homelab-best-effort", run_as_user=472, run_as_group=472, fs_group=472
        ),
        # Prefers daniel-box, where the role's other pods run, so the
        # observability-prepull Job (`flux_prepull_workloads`) has a node to pull onto. A
        # preference, so Grafana still schedules with daniel-box cordoned, at a cold pull.
        **workload.node_affinity_preference(ctx["k8s_primary_node"]),
        "initContainers": [reset],
        "containers": [container],
        "volumes": [
            # Projected, not mounted whole: a whole mount puts datasources.yaml where
            # dashboards are parsed.
            {
                "name": "grafana-provisioning-datasources",
                "projected": {
                    "sources": [
                        {
                            "configMap": {
                                "name": "grafana-provisioning",
                                "items": item("datasources.yaml"),
                            }
                        },
                        {
                            "secret": {
                                "name": "grafana-warehouse-datasource",
                                "items": item("warehouse.yaml"),
                            }
                        },
                    ]
                },
            },
            {
                "name": "grafana-provisioning-dashboards",
                "configMap": {
                    "name": "grafana-provisioning",
                    "items": item("dashboards.yaml"),
                },
            },
            *(
                {
                    "name": f"dashboards-{folder.lower()}",
                    "configMap": {"name": f"grafana-dashboards-{folder.lower()}"},
                }
                for folder in folders
            ),
            {
                "name": "grafana-data",
                "persistentVolumeClaim": {"claimName": "grafana-data"},
            },
        ],
    }
    checksum = _checksum(
        f"  datasources.yaml: |\n{_block(datasources)}"
        f"  dashboards.yaml: |\n{_block(providers)}"
    )
    return [
        _configmap(
            ctx,
            "grafana-provisioning",
            {"datasources.yaml": datasources, "dashboards.yaml": providers},
        ),
        # Recreate: an RWO claim on one node leaves a rolling update's new pod Pending.
        _workload(
            ctx, "Deployment", "grafana", pod, strategy="Recreate", annotations=checksum
        ),
        edge.service(
            ctx,
            "grafana",
            3000,
            port_name="http",
            namespace=ctx["k8s_observability_namespace"],
        ),
    ]


def kube_state_metrics(ctx: Context) -> list[Manifest]:
    """kube-state-metrics, its read grant and its Service.

    It is the only source of the `kube_pod_status_*` and `kube_deployment_status_*` series:
    metrics-server exports none. The ClusterRole stays in step with `--resources` and
    `--custom-resource-state-config`: an unmatched grant is unused privilege, and an
    argument without a grant logs RBAC errors on every resync.
    """

    def read(group: str, *resources: str) -> Manifest:
        return {
            "apiGroups": [group],
            "resources": list(resources),
            "verbs": ["list", "watch"],
        }

    rules = [
        read("", "pods"),
        read("apps", "deployments", "statefulsets", "daemonsets"),
        # For kube_replicaset_owner alone, the pod to Deployment hop in the
        # workload-service rules.
        read("apps", "replicasets"),
        # For kube_node_status_allocatable: dri-device-plugin can wedge while its pod
        # stays Ready.
        read("", "nodes"),
        # For kube_service_status_load_balancer_ingress alone, the MetalLB VIP check.
        read("", "services"),
        # For the soak, snapshot and verify Job durations a landing waits on.
        read("batch", "jobs"),
        # For kube_cronjob_status_last_successful_time alone, pi-peer-backup's run clock.
        read("batch", "cronjobs"),
        # For kube_configmap_annotations alone, and one annotation of it: the
        # `homelab/check-verdict` pi-peer-backup patches onto its verdict ConfigMap. A list
        # grant cannot be narrowed by name, so kube-state-metrics reads every ConfigMap's
        # data in memory. It exports only metadata: --metric-annotations-allowlist names
        # the one annotation, no collector exports `data`, and the Prometheus job drops
        # every other kube_configmap_* family and every series without the annotation. No
        # Secret grant is added, and
        # tests/k8s/flux/test_no_secret_in_a_moved_jobs_configmap.py keeps secret values
        # out of ConfigMaps in any case.
        read("", "configmaps"),
        # The Flux kinds for gotk_resource_info. The collector also watches the CRDs.
        read("kustomize.toolkit.fluxcd.io", "kustomizations"),
        read("source.toolkit.fluxcd.io", "ocirepositories"),
        read("apiextensions.k8s.io", "customresourcedefinitions"),
    ]
    flux_state = json.dumps(ctx["observability_ksm_flux_resource_state"])
    container = {
        "name": "kube-state-metrics",
        "image": ctx["observability_k8s_kube_state_metrics_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            "--resources=pods,deployments,replicasets,statefulsets,daemonsets,nodes,"
            "services,jobs,cronjobs,configmaps",
            # The one ConfigMap annotation exported: the verdict pi-peer-backup writes. It
            # reaches Prometheus as the annotation_homelab_check_verdict label of
            # kube_configmap_annotations.
            "--metric-annotations-allowlist=configmaps=[homelab/check-verdict]",
            # homelab/role and kustomize.toolkit.fluxcd.io/name name the deploy tag that
            # applied a Deployment or DaemonSet. They reach Prometheus as
            # label_homelab_role and label_kustomize_toolkit_fluxcd_io_name on
            # kube_<kind>_labels, which the workload-service recording rules read.
            "--metric-labels-allowlist=pods=[app],"
            "deployments=[app,homelab/role,kustomize.toolkit.fluxcd.io/name],"
            "daemonsets=[homelab/role,kustomize.toolkit.fluxcd.io/name]",
            f"--custom-resource-state-config={flux_state}",
        ],
        "ports": [
            {"name": "metrics", "containerPort": 8080},
            {"name": "telemetry", "containerPort": 8081},
        ],
        "securityContext": workload.hardened_security_context(),
        # The probes hit different ports: /livez on 8080, /readyz on 8081. Neither path
        # exists on the other port, so a swapped liveness probe gets 404 and restarts the
        # container after every start.
        "readinessProbe": _probe("/readyz", 8081, 5, 10),
        "livenessProbe": _probe("/livez", 8080, 5, 10),
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="192Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    pod = {
        **workload.pod_shell(
            "homelab-best-effort",
            service_account="kube-state-metrics",
            run_as_user=65534,
            run_as_group=65534,
            non_root=True,
        ),
        "containers": [container],
    }
    return [
        *_rbac(ctx, "kube-state-metrics", rules),
        _workload(
            ctx, "Deployment", "kube-state-metrics", pod, strategy="RollingUpdate"
        ),
        edge.service(
            ctx,
            "kube-state-metrics",
            8080,
            port_name="metrics",
            extra_ports=[{"name": "telemetry", "port": 8081}],
            namespace=ctx["k8s_observability_namespace"],
        ),
    ]


def prometheus_rules(ctx: Context) -> Manifest:
    """Prometheus's rule files, one key per group in `observability_rule_groups`.

    Each is carried as `files/rules/<group>.yaml` holds it, so the Go templates in a rule's
    annotations reach Prometheus intact. The list names each file because the render has no
    glob: a file it omits never reaches this ConfigMap, and scripts/validate/alert_rules.py
    fails when the two disagree.

    No checksum hashes this ConfigMap into Prometheus's pod template, on purpose:
    Prometheus reloads a changed rule file itself. The decision is marked at the mount in
    `prometheus`.
    """
    return _configmap(
        ctx,
        "prometheus-rules",
        {
            f"{group}.yaml": role_file(ctx, f"files/rules/{group}.yaml") + "\n"
            for group in ctx["observability_rule_groups"]
        },
    )


def prometheus(ctx: Context) -> list[Manifest]:
    """Prometheus's config, its identity, its Deployment and its pinned Service.

    Prometheus authenticates to the API server as itself for the `kubernetes_sd_configs`
    discovery, and presents its bearer token to each kubelet for the cadvisor scrape. The
    grant is read-only, and holds no Secret and no ConfigMap. Without the ServiceAccount the
    pod's token cannot list nodes: discovery then finds zero targets, and the cadvisor job
    reports no series and no error.
    """
    config = _config(ctx, "prometheus.yml.j2")
    rules = [
        {
            "apiGroups": [""],
            "resources": ["nodes", "nodes/metrics", "services", "endpoints", "pods"],
            "verbs": ["get", "list", "watch"],
        },
        # /metrics on the API server is a non-resource URL, which `nodes/metrics` does not
        # cover.
        {"nonResourceURLs": ["/metrics"], "verbs": ["get"]},
    ]
    container = {
        "name": "prometheus",
        "image": ctx["observability_k8s_prometheus_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(
            writable_root="not tried read-only", non_root=True
        ),
        "args": [
            "--config.file=/etc/prometheus/prometheus.yml",
            # Checks prometheus.yml and every rule file every 30s, the interval flag's
            # default, and reloads on a change. It lets a rule edit skip the pod roll.
            "--config.auto-reload",
            "--storage.tsdb.path=/prometheus",
            f"--storage.tsdb.retention.time={ctx['observability_prometheus_retention']}",
            # A second cap, in bytes: the time cap alone cannot bound the claim, and a
            # full claim wedges Prometheus.
            "--storage.tsdb.retention.size="
            f"{ctx['observability_prometheus_retention_size']}",
            # No --web.enable-remote-write-receiver: any pod the fence admits could push
            # series.
        ],
        "ports": [
            {
                "name": "http",
                "containerPort": 9090,
                "hostPort": 9090,
                "hostIP": ctx["observability_query_host_ip"],
            }
        ],
        "volumeMounts": [
            {"name": "prometheus-config", "mountPath": "/etc/prometheus"},
            # DECIDED: rules reload in place. A rule edit reaches the pod through this mount
            # and --config.auto-reload, and the prometheus-rules ConfigMap carries no
            # checksum annotation, so the edit never rolls Prometheus. A roll of this
            # Recreate pod costs an evaluation gap and a WAL replay, and every monitoring
            # slice edits rules. The renderer's checksum/restart skips this ConfigMap too
            # (RELOADED_IN_PLACE in scripts/renderer/renderer_lib/restart.py).
            # prometheus.yml keeps its checksum and still rolls the pod. Two things hold
            # it: the mount is a whole directory, because a subPath mount never sees a
            # ConfigMap update, and it sits beside /etc/prometheus, which is the
            # prometheus-config volume. test_observability_config_rolls_one_workload.py
            # fails if Prometheus mounts the rules without the reload flag.
            {
                "name": "prometheus-rules",
                "mountPath": "/etc/prometheus-rules",
                "readOnly": True,
            },
            {"name": "prometheus-data", "mountPath": "/prometheus"},
            # /etc, not /run/secrets, which would shadow the ServiceAccount token.
            {
                "name": "prometheus-scrape-creds",
                "mountPath": "/etc/prometheus-scrape-creds",
                "readOnly": True,
            },
        ],
        "readinessProbe": _probe("/-/ready", 9090, 15, 10),
        # 30s + 10x30s: a full-WAL replay after an OOM kill outlasts a clean restart's 20s
        # to Ready.
        "livenessProbe": _probe(
            "/-/healthy", 9090, 30, 30, timeoutSeconds=5, failureThreshold=10
        ),
        # The request governs eviction order: below the working set, Prometheus is evicted
        # early. The limit leaves headroom because an OOMKill loses the unflushed head
        # block.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="3Gi", cpu_request="50m", mem_request="1728Mi"
        ),
    }
    pod = {
        # Tier 1: monitor-bridge, itself homelab-critical, reads this Prometheus every
        # cycle for its disk, memory, OOM, restart and PVC verdicts.
        **workload.pod_shell(
            "homelab-critical",
            service_account="prometheus",
            run_as_user=65534,
            run_as_group=65534,
            fs_group=65534,
        ),
        "containers": [container],
        "volumes": [
            {"name": "prometheus-config", "configMap": {"name": "prometheus-config"}},
            {"name": "prometheus-rules", "configMap": {"name": "prometheus-rules"}},
            {
                "name": "prometheus-data",
                "persistentVolumeClaim": {"claimName": "prometheus-data"},
            },
            # 0444: prometheus runs as nobody, and a Secret volume's files are root-owned.
            {
                "name": "prometheus-scrape-creds",
                "secret": {
                    "secretName": "prometheus-scrape-credentials",
                    "defaultMode": 0o444,
                },
            },
        ],
    }
    service = _pinned_service(
        ctx, "prometheus", ctx["observability_prometheus_cluster_ip"], [9090]
    )
    # Headlamp's Prometheus plugin finds its backend by this label and queries it through
    # the API server's service proxy; k8s/roles/headlamp/builder.py:prometheus_proxy_rbac holds the
    # matching grant. Without the label the plugin loads and every chart is empty, with no
    # error.
    service["metadata"]["labels"] = {"headlamp-prometheus": "true"}
    return [
        _configmap(ctx, "prometheus-config", {"prometheus.yml": config}),
        *_rbac(ctx, "prometheus", rules),
        # Recreate: an RWO claim on one node leaves a rolling update's new pod Pending.
        _workload(
            ctx,
            "Deployment",
            "prometheus",
            pod,
            strategy="Recreate",
            annotations=_checksum(_block(config)),
        ),
        service,
    ]
