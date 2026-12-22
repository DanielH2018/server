"""nut's manifests: its config Secret, the Deployment, the upsd Service and the mirror probe's tag."""

from renderer.builders import edge, workload
from renderer.builders.payload import opaque_secret, payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

PORT = 3493
# The files of /etc/nut, each a payload template under `templates/config/`.
CONFIG_FILES = [
    "nut.conf",
    "ups.conf",
    "upsd.conf",
    "upsd.users",
    "upsmon.conf",
    "upssched.conf",
]


# DECIDED: nut renders no `homelab/role` label (#3388, operator decision 2026-10-05). Arming it
# adds the label to this Deployment and restarts the UPS monitor once, which leaves about a
# minute without power-cut shutdown coverage. Flux's own prune tracks nut's objects by its
# inventory, not by that label.
PRUNE_LABEL = False


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ghcr-mirror-probe-configmap.yaml": [ghcr_mirror_probe(ctx)],
        "service.yaml": [service(ctx)],
    }


def config_secret(ctx: Context) -> Manifest:
    """The files of /etc/nut, which the entrypoint copies from the mount.

    A Secret, not a ConfigMap, because `upsd.users` and `upsmon.conf` carry passwords. The
    files are not baked into the image, which is public on GHCR.
    """
    return opaque_secret(
        ctx,
        "nut-config",
        {name: payload(ctx, f"config/{name}.j2") for name in CONFIG_FILES},
    )


def deployment(ctx: Context) -> Manifest:
    container = {
        "name": "nut",
        "image": workload.built_image(ctx, "nut"),
        "imagePullPolicy": "IfNotPresent",
        # A loopback publish for the host's secondary upsmon, which runs the real
        # `systemctl poweroff`.
        "ports": [{"containerPort": PORT, "hostIP": "127.0.0.1", "hostPort": PORT}],
        # Privileged: k8s has no `devices:` whitelist, so a non-privileged pod's cgroup
        # refuses a hostPath'd USB node. Containment: own built image, pinned node,
        # loopback hostPort only.
        "securityContext": {
            "privileged": True,
            **workload.root_filesystem(
                writable_root="upsmon writes its POWERDOWNFLAG to /etc/killpower when it raises FSD",
            ),
        },
        "env": [{"name": "TZ", "value": ctx["tz"]}],
        "volumeMounts": [
            {"name": "nut-config", "mountPath": "/nut-config", "readOnly": True},
            {"name": "nut-usb", "mountPath": "/dev/bus/usb"},
        ],
        "livenessProbe": {
            "exec": {
                "command": [
                    "/bin/sh",
                    "-c",
                    f"upsc {ctx.get('nut_ups_name', 'apc-ups')}@localhost battery.charge",
                ]
            },
            "initialDelaySeconds": 30,
            "periodSeconds": 30,
        },
        # upsd binds its port only after enumerating the USB UPS; without this peanut and
        # HA get connection-refused on every deploy.
        "readinessProbe": {
            "tcpSocket": {"port": PORT},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
            "failureThreshold": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["nut_k8s_cpu_limit"],
            mem_limit=ctx["nut_k8s_mem_limit"],
            cpu_request=ctx["nut_k8s_cpu_request"],
            mem_request=ctx["nut_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "nut", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: the USB device and the loopback hostPort are node-exclusive.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "nut"}},
            "template": {
                "metadata": {"labels": {"app": "nut", "netpol-baseline": "enforced"}},
                "spec": {
                    # A physical pin to the USB UPS, not a preference: it does not unwind
                    # with the drain's L2/VIP pins.
                    "nodeSelector": {"kubernetes.io/hostname": "daniel-server"},
                    **workload.pod_shell(tier_priority_class(ctx["services"], "nut")),
                    "containers": [container],
                    "volumes": [
                        {"name": "nut-config", "secret": {"secretName": "nut-config"}},
                        {"name": "nut-usb", "hostPath": {"path": "/dev/bus/usb"}},
                    ],
                },
            },
        },
    }


def service(ctx: Context) -> Manifest:
    """The in-cluster upsd endpoint.

    Its callers are the peanut web UI and Home Assistant's NUT integration, both pods, and
    daniel-box's host secondary upsmon (`hosts/components/nut-secondary`). upsd's own auth
    in `upsd.users` still applies on top of network reachability.
    """
    upsd = edge.service(ctx, "nut", PORT)
    # DECIDED: the ClusterIP is pinned, because daniel-box's host package renders it literally
    # into upsmon.conf (H7.33). An auto-assigned address would change on a Service recreate and
    # strand the shutdown chain on a value nothing re-resolves. The pin equals the address the
    # Service already held, so applying it changes nothing live. The package's copy is
    # `nut_host_upsd_clusterip` in hosts/components/nut-secondary/component.yml, and
    # hosts/tests/host_config/test_nut_host_secondary.py pins the two together.
    upsd["spec"] = {"clusterIP": ctx["nut_k8s_cluster_ip"], **upsd["spec"]}
    return upsd


def ghcr_mirror_probe(ctx: Context) -> Manifest:
    """The image node-exporter's `ghcr-mirror-pull` sidecar GETs through each node's mirror.

    It is nut's own image, at the content tag this render pulls. nut is the image the
    ghcr.io mirror exists for, because it must cold-start during a WAN outage. Only nut's
    render holds that tag (`k8s_built_image_tags` holds a role's own builds alone), so the
    tag ships from here and the sidecar mounts this ConfigMap from node-exporter's role.

    No pod of this role names the ConfigMap, so a tag move adds nothing to nut's
    `checksum/restart`. The tag move rolls nut through its image ref anyway. The sidecar
    re-reads the mount on every write, so node-exporter does not roll either.

    The repository and the tag are separate keys, never one `<repo>:<tag>` string, so the
    renderer's built-image ref scan does not read this object as a ref. The repository is
    the one promote pushes to, under `scripts/renderer/renderer_lib/images.py:GHCR`.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "nut-ghcr-mirror-probe",
            "namespace": ctx["k8s_namespace"],
        },
        "data": {
            "repository": "danielh2018/nut",
            "tag": ctx["k8s_built_image_tags"]["nut"].split("@")[0],
        },
    }
