"""observability's Claude Code telemetry stack: the OTLP collector, Loki and Tempo."""

from collections.abc import Sequence

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

from .common import (
    _block,
    _checksum,
    _config,
    _configmap,
    _pinned_service,
    _probe,
    _workload,
)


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
    image: str,
    config_key: str,
    data_path: str,
    port: int,
    mem_limit_mib: int,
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
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "args": [f"-config.file=/etc/{name}/{config_key}"],
        "securityContext": workload.hardened_security_context(non_root=True),
        # Go grows the heap to twice what is live before it collects, whatever the container
        # limit is. A quarter of the limit stays free for memory the runtime does not count.
        "env": [{"name": "GOMEMLIMIT", "value": f"{mem_limit_mib * 3 // 4}MiB"}],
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
            {"name": f"{name}-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": _probe(ready, port, 20, 10),
        "livenessProbe": _probe(
            ready, port, 30, 30, timeoutSeconds=5, failureThreshold=6
        ),
        "resources": workload.container_resources(
            cpu_limit="1",
            mem_limit=f"{mem_limit_mib}Mi",
            cpu_request="50m",
            mem_request="128Mi",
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
            {"name": f"{name}-tmp", "emptyDir": {}},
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
    # A query for a week of raw events filled 1 GiB and stalled Loki for minutes.
    return _store(
        ctx,
        "loki",
        ctx["k8s_loki_image"],
        "loki.yaml",
        "/loki",
        3100,
        mem_limit_mib=2048,
    )


def tempo(ctx: Context) -> list[Manifest]:
    return _store(
        ctx,
        "tempo",
        ctx["observability_k8s_tempo_image"],
        "config.yaml",
        "/var/tempo",
        3200,
        mem_limit_mib=1024,
        extra_ports=[("otlp-grpc", 4317)],
    )
