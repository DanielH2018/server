"""gpu-exporter's manifests: the exporter script and the DaemonSet that runs it on each node."""

from renderer.builders import workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest


# The `gpu` scrape job discovers each pod, and a ClusterIP over two pods would flip one series
# between two GPUs.
OMITTED_DEFAULTS = ["service.yaml"]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"configmap.yaml": [configmap(ctx)], "daemonset.yaml": [daemonset(ctx)]}


def configmap(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "gpu-exporter", "namespace": ctx["k8s_namespace"]},
        # A file, never a payload template: Jinja would read a label set such as
        # `{card="card1",driver="amdgpu"}`.
        "data": {"gpu_exporter.py": role_file(ctx, "files/gpu_exporter.py") + "\n"},
    }


def daemonset(ctx: Context) -> Manifest:
    """One exporter pod per node, unprivileged, with no Service.

    A GPU is a node property and the nodes carry different GPUs, so one replica behind a
    ClusterIP would flip a single series between two GPUs. Every file the exporter reads is
    world-readable sysfs, where `intel_gpu_top` would need CAP_PERFMON and cover only Intel.
    """
    port = ctx["container_item"]["port"]
    container = {
        "name": "gpu-exporter",
        "image": ctx["gpu_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "python",
            "/opt/gpu-exporter/gpu_exporter.py",
            "--port",
            str(port),
            "--sysfs-root",
            "/host/sys",
        ],
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            # The read-only root leaves nowhere to write a .pyc, and the interpreter would
            # retry on every import.
            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        ],
        # 65534 is nobody: no file the exporter opens needs a group or a capability.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=65534, run_as_group=65534
        ),
        "ports": [{"name": "metrics", "containerPort": port}],
        # tcpSocket, not httpGet on /metrics: tests/k8s/rendered_properties/
        # _scrape_property_rows.py refuses a kubelet probe of a metrics route below a 300s
        # period. `homelab_gpu_info` reports whether a GPU is present; it is no restart cause.
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 10,
            "periodSeconds": 30,
            "failureThreshold": 3,
        },
        "readinessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 3,
            "periodSeconds": 10,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["gpu_exporter_k8s_cpu_limit"],
            mem_limit=ctx["gpu_exporter_k8s_mem_limit"],
            cpu_request=ctx["gpu_exporter_k8s_cpu_request"],
            mem_request=ctx["gpu_exporter_k8s_mem_request"],
        ),
        "volumeMounts": [
            {
                "name": "gpu-exporter-script",
                "mountPath": "/opt/gpu-exporter",
                "readOnly": True,
            },
            {
                "name": "gpu-exporter-host-sys",
                "mountPath": "/host/sys",
                "readOnly": True,
            },
        ],
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "gpu-exporter", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "revisionHistoryLimit": 3,
            "selector": {"matchLabels": {"app": "gpu-exporter"}},
            "template": {
                "metadata": {
                    # The shared baseline policy names the scraper, so the role adds no
                    # NetworkPolicy.
                    "labels": {"app": "gpu-exporter", "netpol-baseline": "enforced"}
                },
                # No hostNetwork: a pod IP keeps the listener off the nodes' LAN
                # interfaces, so no ufw allow is needed.
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "gpu-exporter-script",
                            "configMap": {"name": "gpu-exporter"},
                        },
                        # The whole of /sys: a card directory and its driver link resolve
                        # into /sys/devices and /sys/bus/pci/drivers, and a dangling driver
                        # link reads as "not a GPU" in discover_cards().
                        {
                            "name": "gpu-exporter-host-sys",
                            "hostPath": {"path": "/sys", "type": "Directory"},
                        },
                    ],
                },
            },
        },
    }
