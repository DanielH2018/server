"""The WireGuard sidecar that tunnels a pod's egress through Mullvad.

qbittorrent and slskd run it. Each pod also carries `sidecar_volumes`, and the
`net.ipv4.conf.all.src_valid_mark` sysctl, which wg-quick aborts on when it must write it
and `/proc/sys` is read-only. The pod-level `securityContext` belongs to the caller, and so does
the claim `<app>-modcache`, a `k8s_claims` entry of its role.

The gate in `netns-reset.sh` fences one uid, the pod's `puid`. A container that runs as
another uid is not held off eth0 while the tunnel is down.
"""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest

# One /15 on purpose: the mod adds a route per entry, and 10.42.0.0/16 duplicates flannel's route,
# which makes wg-quick tear the tunnel down. The /15 covers the pod and Service CIDRs, and
# nothing else stays off the tunnel.
LAN_NETWORKS = "10.42.0.0/15"
# Where the `<app>-mullvad` volume mounts. The mod reads `key` and `account` there.
SECRET_MOUNT = "/mullvad"


def sidecar(ctx: Context, app: str, *, dns: str | None = None) -> Manifest:
    """The `wireguard` native sidecar: an init container with `restartPolicy: Always`.

    Ordinary pod containers start in parallel, so the app could reach its peers in the
    seconds before the tunnel and its kill-switch exist, over eth0 in the clear. A sidecar's
    startupProbe holds the pod's other containers until wg0 is up.

    Args:
        ctx: The role's render context.
        app: Names the pod's volumes the sidecar mounts (`sidecar_volumes`).
        dns: A resolver that replaces Mullvad's. Once wg0 is up, wg-quick points the whole
            pod's resolv.conf at it, so a pod that looks up cluster names passes CoreDNS's
            address. None keeps Mullvad's.
    """
    return {
        "name": "wireguard",
        "image": ctx["k8s_wireguard_image"],
        "imagePullPolicy": "IfNotPresent",
        "restartPolicy": "Always",
        # The pod netns outlives the container, so a restart inherits the dead wg0, rules,
        # routes and kill-switch. The reset runs before /init on every start, and `exec`
        # keeps /init as PID 1, which s6 requires.
        "command": [
            "/bin/sh",
            "-c",
            "/opt/netns-reset/netns-reset.sh && exec /init",
        ],
        # NET_RAW: the kill-switch initialises the iptables `raw` table. Not privileged; no
        # SYS_MODULE. The Mullvad mod builds wg0; docker-mods installs a mod by copying it over /.
        "securityContext": workload.hardened_security_context(
            writable_root="docker-mods skips the Mullvad mod on a read-only root",
            add=[
                "NET_ADMIN",
                "NET_RAW",
                "CHOWN",
                "SETUID",
                "SETGID",
                "FOWNER",
                "DAC_OVERRIDE",
            ],
        ),
        "env": [
            *workload.lsio_env(ctx),
            {"name": "DOCKER_MODS", "value": ctx["k8s_wireguard_mod"]},
            {"name": "FILE__MULLVAD_PRIVATE_KEY", "value": f"{SECRET_MOUNT}/key"},
            {"name": "FILE__MULLVAD_ACCOUNT", "value": f"{SECRET_MOUNT}/account"},
            {"name": "MULLVAD_LOCATION", "value": ctx["k8s_wireguard_location"]},
            {"name": "LAN_NETWORKS", "value": LAN_NETWORKS},
            *([{"name": "MULLVAD_DNS", "value": dns}] if dns else []),
        ],
        "volumeMounts": [
            {"name": f"{app}-wireguard", "mountPath": "/config"},
            # The mod cache, so a later start survives an lscr.io outage by applying the
            # cached copy. `mullvad-address.sh` saves the tunnel address there too.
            {"name": f"{app}-modcache", "mountPath": "/modcache"},
            {"name": f"{app}-mullvad", "mountPath": SECRET_MOUNT, "readOnly": True},
            {"name": "netns-reset", "mountPath": "/opt/netns-reset", "readOnly": True},
            # The image runs every file here between the mod and wg-quick. One file, not the
            # volume, or it would run the netns reset a second time.
            {
                "name": "netns-reset",
                "mountPath": "/custom-cont-init.d/mullvad-address.sh",
                "subPath": "mullvad-address.sh",
                "readOnly": True,
            },
        ],
        "startupProbe": {
            # The gate: `wg show wg0` fails until the tunnel exists, the window the app must
            # not run in.
            "exec": {"command": ["sh", "-c", "wg show wg0 >/dev/null 2>&1"]},
            "periodSeconds": 5,
            # 5 min: a first start resolves api.mullvad.net and negotiates a relay, slower
            # on a cold mod pull.
            "failureThreshold": 60,
        },
        "livenessProbe": {
            # Both signals: with the mod failed, a bare reach for 1.1.1.1 leaks out eth0 and
            # passes. Tolerant: only a sustained outage restarts the tunnel.
            "exec": {
                "command": [
                    "sh",
                    "-c",
                    "wg show wg0 >/dev/null 2>&1 && curl -fsm 10 https://1.1.1.1 >/dev/null",
                ]
            },
            "initialDelaySeconds": 30,
            "periodSeconds": 60,
            "timeoutSeconds": 15,
            "failureThreshold": 6,
        },
        "resources": workload.container_resources(
            cpu_limit="1",
            mem_limit="256Mi",
            cpu_request="50m",
            mem_request="32Mi",
        ),
    }


def netns_reset_configmap(ctx: Context, app: str, reset: str, address: str) -> Manifest:
    """The ConfigMap `<app>-netns-reset`, the two scripts the sidecar runs at every start.

    Args:
        ctx: The role's render context.
        app: The pod's app name.
        reset: The text of qbittorrent's `files/netns-reset.sh`, which runs before the image's
            init. The caller's own builder reads both scripts, so that a role that reads them
            from qbittorrent holds that edge.
        address: The text of qbittorrent's `files/mullvad-address.sh`, which runs between the
            Mullvad mod and wg-quick.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": f"{app}-netns-reset", "namespace": ctx["k8s_namespace"]},
        "data": {
            "netns-reset.sh": f"{reset}\n",
            "mullvad-address.sh": f"{address}\n",
        },
    }


def sidecar_volumes(app: str) -> list[Manifest]:
    """The pod volumes `sidecar` mounts, none of which another container may write.

    `<app>-wireguard` holds what the image writes to `/config`, which each start rebuilds, and the
    resolv.conf `netns-reset.sh` saves, which must outlive a container and not a pod.
    `<app>-mullvad` projects the device key `<app>-mullvad` and the account.

    DECIDED: both pods read qbittorrent's account Secret, not a copy, because both devices sit
    on the one Mullvad account.
    """
    return [
        {"name": f"{app}-wireguard", "emptyDir": {"sizeLimit": "64Mi"}},
        {
            "name": f"{app}-modcache",
            "persistentVolumeClaim": {"claimName": f"{app}-modcache"},
        },
        {
            "name": f"{app}-mullvad",
            "projected": {
                "defaultMode": 0o400,
                "sources": [
                    {"secret": {"name": f"{app}-mullvad"}},
                    {"secret": {"name": "qbittorrent-mullvad-account"}},
                ],
            },
        },
        {
            "name": "netns-reset",
            "configMap": {"name": f"{app}-netns-reset", "defaultMode": 0o555},
        },
    ]


def src_valid_mark() -> Manifest:
    """The pod `securityContext` sysctl wg-quick needs set before it starts.

    wg-quick aborts when it must write `src_valid_mark` itself, because `/proc/sys` is
    read-only in a pod.
    """
    return {
        "securityContext": {
            "sysctls": [{"name": "net.ipv4.conf.all.src_valid_mark", "value": "1"}]
        }
    }
