"""smartctl-exporter's manifests: the DaemonSet that reads each node's NVMe drive."""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest

# The `smartctl` scrape job discovers each pod, and a ClusterIP over two pods would flip one
# series between two drives.
OMITTED_DEFAULTS = ["service.yaml"]

# The one device each node's drive answers on. /dev also holds Longhorn's iSCSI disks, which
# smartctl errors on, and naming a device turns the exporter's scan off.
DEVICE = "/dev/nvme0"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"daemonset.yaml": [daemonset(ctx)]}


def daemonset(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    container = {
        "name": "smartctl-exporter",
        "image": ctx["smartctl_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            f"--smartctl.device={DEVICE}",
            f"--smartctl.interval={ctx['smartctl_exporter_k8s_poll_interval']}",
            f"--web.listen-address=:{port}",
        ],
        # Root and privileged, over the image's `nobody`: the device cgroup refuses the open
        # otherwise, and k8s has no per-device grant short of a device plugin.
        "securityContext": {
            "privileged": True,
            "runAsUser": 0,
            **workload.root_filesystem(),
        },
        "ports": [{"name": "metrics", "containerPort": port}],
        # tcpSocket: a kubelet probe of /metrics would run smartctl.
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
            cpu_limit=ctx["smartctl_exporter_k8s_cpu_limit"],
            mem_limit=ctx["smartctl_exporter_k8s_mem_limit"],
            cpu_request=ctx["smartctl_exporter_k8s_cpu_request"],
            mem_request=ctx["smartctl_exporter_k8s_mem_request"],
        ),
        "volumeMounts": [{"name": "smartctl-exporter-nvme", "mountPath": DEVICE}],
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "smartctl-exporter", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "revisionHistoryLimit": 3,
            "selector": {"matchLabels": {"app": "smartctl-exporter"}},
            "template": {
                "metadata": {
                    # The shared baseline policy names the scraper, so the role adds no
                    # NetworkPolicy.
                    "labels": {
                        "app": "smartctl-exporter",
                        "netpol-baseline": "enforced",
                    }
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "smartctl-exporter-nvme",
                            "hostPath": {"path": DEVICE, "type": "CharDevice"},
                        }
                    ],
                },
            },
        },
    }
