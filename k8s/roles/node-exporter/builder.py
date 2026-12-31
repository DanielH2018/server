"""node-exporter's manifests: the DaemonSet of the exporter and its two textfile sidecars."""

from renderer.builders import workload
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest

# The mount each sidecar writes its `.prom` file to, which the exporter reads.
ISCSI = "node-exporter-iscsi-textfile"
GHCR = "node-exporter-ghcr-mirror-textfile"

# The uid and gid of all three containers. The pod has a view of the host's processes, so no
# other workload runs under this id.
UID = 19100


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {"daemonset.yaml": [daemonset(ctx)]}


def daemonset(ctx: Context) -> Manifest:
    volumes = [
        {"name": "node-exporter-proc", "hostPath": {"path": "/proc"}},
        {"name": "node-exporter-sys", "hostPath": {"path": "/sys"}},
        {"name": "node-exporter-rootfs", "hostPath": {"path": "/"}},
        {
            "name": "node-exporter-textfile",
            "hostPath": {
                "path": "/var/lib/node-exporter-textfile",
                "type": "DirectoryOrCreate",
            },
        },
        # An emptyDir each, not the hostPath, so no sidecar needs write access to the host.
        *({"name": name, "emptyDir": {"sizeLimit": "1Mi"}} for name in (ISCSI, GHCR)),
        # A directory mount, never a subPath, so the kubelet swaps in a new tag without a
        # roll. Optional: a missing ConfigMap reports down.
        {
            "name": "node-exporter-ghcr-mirror-probe",
            "configMap": {"name": "nut-ghcr-mirror-probe", "optional": True},
        },
    ]
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "node-exporter", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"matchLabels": {"app": "node-exporter"}},
            "template": {
                "metadata": {
                    "labels": {"app": "node-exporter", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell("homelab-best-effort"),
                    # The 9100 listener is host-firewalled except for the server node's
                    # LAN IP (k3s_join_agent_ports). Cross-node scrapes arrive
                    # masqueraded, not over the vxlan.
                    "hostNetwork": True,
                    "hostPID": True,
                    "containers": [
                        exporter(ctx),
                        iscsi_sessions(ctx),
                        mirror_pull(ctx),
                    ],
                    "volumes": volumes,
                },
            },
        },
    }


def exporter(ctx: Context) -> Manifest:
    """The exporter, which reads the host through read-only hostPath mounts."""
    return {
        "name": "node-exporter",
        "image": ctx["node_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": [
            "--path.procfs=/host/proc",
            "--path.rootfs=/rootfs",
            "--path.sysfs=/host/sys",
            "--collector.drm",
            # Exclusion stops at var/lib/kubelet/pods: Longhorn's CSI mounts under plugins/
            # stay scraped so node_filesystem_readonly reports a journal-abort remount.
            "--collector.filesystem.mount-points-exclude="
            "^/(sys|proc|dev|host|etc|run|var/lib/kubelet/pods)($|/)",
            # A pod's virtual cable, under a random name that changes at each restart.
            "--collector.netclass.ignored-devices=^veth",
            "--collector.netdev.device-exclude=^veth",
            # The flag repeats: the host's directory, then one per sidecar.
            "--collector.textfile.directory=/textfile",
            "--collector.textfile.directory=/iscsi-textfile",
            "--collector.textfile.directory=/ghcr-mirror-textfile",
        ],
        "ports": [{"containerPort": 9100}],
        "securityContext": _security_context(),
        # An exec, not an HTTP probe on /metrics: the kubelet closes early and node_exporter
        # logs a `connection reset` line per family. It renders metrics on purpose, because
        # only that times out on a wedged collector: a dead NFS mount leaves `/` answering.
        "livenessProbe": {
            "exec": {
                "command": [
                    *["wget", "-q", "-T", "5", "-O", "/dev/null"],
                    "http://127.0.0.1:9100/metrics",
                ]
            },
            "initialDelaySeconds": 15,
            "periodSeconds": 60,
            # A render takes ~50ms; the headroom covers growth in the mount and disk count.
            "timeoutSeconds": 5,
        },
        # Without a readiness probe the rollout goes green on a container that never served
        # a scrape. `/` gates /metrics too, because they share one listener.
        "readinessProbe": {
            "httpGet": {"path": "/", "port": 9100},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
            "timeoutSeconds": 3,
        },
        "volumeMounts": [
            {"name": "node-exporter-proc", "mountPath": "/host/proc", "readOnly": True},
            {"name": "node-exporter-sys", "mountPath": "/host/sys", "readOnly": True},
            {
                "name": "node-exporter-rootfs",
                "mountPath": "/rootfs",
                "readOnly": True,
                # Without it a mount created on the host after pod start never enters
                # /rootfs. One-way, so the pod cannot mount into the host.
                "mountPropagation": "HostToContainer",
            },
            {
                "name": "node-exporter-textfile",
                "mountPath": "/textfile",
                "readOnly": True,
            },
            {"name": ISCSI, "mountPath": "/iscsi-textfile", "readOnly": True},
            {"name": GHCR, "mountPath": "/ghcr-mirror-textfile", "readOnly": True},
        ],
        # 1 core, not 200m: at 200m the exporter throttled on 42% of CFS periods, slowing
        # every scrape and probe.
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="128Mi", cpu_request="20m", mem_request="32Mi"
        ),
    }


def _security_context() -> Manifest:
    return workload.hardened_security_context(
        non_root=True, run_as_user=UID, run_as_group=UID
    )


def _sidecar(ctx: Context, name: str, script: str) -> Manifest:
    """The fields every sidecar opens with: the exporter's image running a role script.

    A sidecar, not a host timer: this DaemonSet reaches both nodes and Flux applies it. The
    script is inlined so a change rolls the pod. A sidecar has no probe: a readiness probe
    would let its check pull the exporter out of the Kustomization's wait.
    """
    return {
        "name": name,
        "image": ctx["node_exporter_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", role_file(ctx, f"files/{script}") + "\n"],
    }


def _sidecar_resources() -> Manifest:
    return workload.container_resources(
        cpu_limit="100m", mem_limit="16Mi", cpu_request="5m", mem_request="8Mi"
    )


def iscsi_sessions(ctx: Context) -> Manifest:
    return {
        **_sidecar(ctx, "iscsi-sessions", "iscsi-sessions.sh"),
        "securityContext": _security_context(),
        "volumeMounts": [
            {"name": "node-exporter-sys", "mountPath": "/host/sys", "readOnly": True},
            {"name": ISCSI, "mountPath": "/iscsi-textfile"},
        ],
        "resources": _sidecar_resources(),
    }


def mirror_pull(ctx: Context) -> Manifest:
    """The sidecar that GETs nut's image through each node's zot mirror of ghcr.io.

    It is here because this pod is hostNetwork on every node: its GET leaves the host netns
    as containerd's pulls do, so the mirror's fence judges it by the same node grant. It GETs
    the tag the `nut` role's `nut-ghcr-mirror-probe` ConfigMap carries.
    """
    prefix = next(
        entry["prefix"]
        for entry in ctx["k8s_zot_upstreams"]
        if entry["host"] == "ghcr.io"
    )
    port = ctx["k8s_zot_port"]
    # Every node pulls through zot, under its prefix for the upstream: the registry node on
    # zot's loopback hostPort, the others on its pinned ClusterIP.
    endpoints = [
        {
            "name": "NODE_NAME",
            "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
        },
        {"name": "REGISTRY_NODE", "value": ctx["k8s_zot_node"]},
        {"name": "LOCAL_ENDPOINT", "value": f"http://localhost:{port}"},
        {
            "name": "REMOTE_ENDPOINT",
            "value": f"http://{ctx['k8s_zot_cluster_ip']}:{port}",
        },
        {"name": "PREFIX", "value": f"{prefix}/"},
    ]
    return {
        **_sidecar(ctx, "ghcr-mirror-pull", "ghcr-mirror-pull.sh"),
        "env": endpoints,
        "securityContext": _security_context(),
        "volumeMounts": [
            {
                "name": "node-exporter-ghcr-mirror-probe",
                "mountPath": "/ghcr-mirror-probe",
                "readOnly": True,
            },
            {"name": GHCR, "mountPath": "/ghcr-mirror-textfile"},
        ],
        "resources": _sidecar_resources(),
    }
