"""observability's metrics plane: Prometheus, kube-state-metrics, Alertmanager and their doors."""

import json

from renderer.builders import edge, workload
from renderer.builders.payload import payload, role_file
from renderer.builders.role import Context, Manifest

from .common import (
    _block,
    _checksum,
    _config,
    _configmap,
    _lan_door,
    _metadata,
    _pinned_service,
    _probe,
    _rbac,
    _workload,
)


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
    every host tool. The operator accepts the unauthenticated LAN read, silence comments and
    creators included. The door is narrow on purpose:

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
    check that watches it from outside. Prometheus sends alerts to the Service and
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
        # Pinned for the reason at Prometheus's nodeSelector.
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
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
        # Pinned for the reason at Prometheus's nodeSelector.
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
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
        "securityContext": workload.hardened_security_context(non_root=True),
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
            {"name": "prometheus-tmp", "mountPath": "/tmp"},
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
        # DECIDED: Prometheus, Alertmanager and kube-state-metrics are pinned to
        # k8s_primary_node, so K8sNodeNotReady can page when daniel-server is off. A pod with
        # a Longhorn volume never leaves a dead node by itself. A preference is not enough: a
        # pod rescheduled during a reboot stays where it landed. The pin costs little, because
        # nothing reschedules while the primary node, which holds the control plane, is down.
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
        "containers": [container],
        "volumes": [
            {"name": "prometheus-config", "configMap": {"name": "prometheus-config"}},
            {"name": "prometheus-rules", "configMap": {"name": "prometheus-rules"}},
            {
                "name": "prometheus-data",
                "persistentVolumeClaim": {"claimName": "prometheus-data"},
            },
            {"name": "prometheus-tmp", "emptyDir": {}},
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
