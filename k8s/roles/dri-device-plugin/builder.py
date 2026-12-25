"""dri-device-plugin's manifest: the DaemonSet that advertises the render node."""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest

NAME = "dri-device-plugin"
SOCKET = "dri-device-plugin-socket"
DEV = "dri-device-plugin-dev"


def device(count: int) -> str:
    return f"""\
name: dri
groups:
  - count: {count}
    paths:
      - path: /dev/dri/renderD128
"""


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"daemonset.yaml": [daemonset(ctx)]}


def daemonset(ctx: Context) -> Manifest:
    container = {
        "name": "generic-device-plugin",
        "image": ctx["dri_device_plugin_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": ["--device", device(ctx["dri_device_plugin_count"])],
        "ports": [{"name": "http", "containerPort": 8080}],
        # The one privileged component in the media stack: registering the device-plugin
        # gRPC socket and handing the kubelet device file descriptors need privilege, so the
        # consumers stay unprivileged.
        "securityContext": {"privileged": True, "readOnlyRootFilesystem": True},
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="60Mi", cpu_request="10m", mem_request="20Mi"
        ),
        "volumeMounts": [
            {"name": SOCKET, "mountPath": "/var/lib/kubelet/device-plugins"},
            {"name": DEV, "mountPath": "/dev"},
        ],
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        # kube-system: an extended resource is a node property, so every namespace's pods can
        # request it once it is advertised.
        "metadata": {
            "name": NAME,
            "namespace": "kube-system",
            "labels": {"app": NAME},
        },
        "spec": {
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME}},
                "spec": {
                    # Losing the plugin leaves jellyfin unschedulable, so it must
                    # not be evicted. The container never calls the API server, so a
                    # privileged pod mounts no token.
                    **workload.pod_shell("system-node-critical"),
                    # An arm64 board has a renderD128 of its own that cannot run jellyfin's
                    # VAAPI encode, and the toleration below admits this pod to any tainted node.
                    "nodeSelector": {"kubernetes.io/arch": "amd64"},
                    "tolerations": [{"operator": "Exists", "effect": "NoSchedule"}],
                    "containers": [container],
                    "volumes": [
                        # The kubelet's plugin-registration socket directory, where the
                        # plugin announces itself.
                        {
                            "name": SOCKET,
                            "hostPath": {"path": "/var/lib/kubelet/device-plugins"},
                        },
                        {"name": DEV, "hostPath": {"path": "/dev"}},
                    ],
                },
            },
        },
    }
