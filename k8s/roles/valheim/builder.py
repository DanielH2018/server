"""valheim's manifests: the dedicated server and the UDP Service on the node's address."""

from renderer.builders import workload
from renderer.builders.role import Context, Manifest

GAME_PORT = 2456
QUERY_PORT = 2457
# Covers the first-boot image pull plus SteamCMD's download.
ROLLOUT_TIMEOUT = "1800s"

# Both locations: /config/bepinex/plugins survives updates, and /opt/valheim/bepinex is what
# loads. Wipe-then-copy into `homelab/`, so dropping a mod from valheim_k8s_mods removes its
# DLL.
INSTALL_MODS = """\
cfg=/config/bepinex/plugins/homelab
rm -rf "$cfg"
mkdir -p "$cfg"
cp /mods/*.dll "$cfg/"
live=/opt/valheim/bepinex/BepInEx/plugins
if [ -d "$live" ]; then
  rm -rf "$live/homelab"
  mkdir -p "$live/homelab"
  cp /mods/*.dll "$live/homelab/"
fi
echo "installed plugins:"
ls -l "$cfg"
"""

# UDP has no LISTEN state: grep a bound :2456 (hex 0998) socket, not touching the game
# protocol. Both tables: the server binds v6, so the socket appears only in /proc/net/udp6.
PORT_IS_BOUND = {
    "command": ["sh", "-c", "grep -q ':0998 ' /proc/net/udp /proc/net/udp6"]
}

VOLUME_MOUNTS = [
    {"name": "valheim-config", "mountPath": "/config"},
    {"name": "valheim-server", "mountPath": "/opt/valheim"},
]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "service.yaml": [service(ctx)],
    }


def service(ctx: Context) -> Manifest:
    """The Service on the node's own address, which the router's port-forward targets.

    The router forwards only to a DHCP/ARP-known device. Raw UDP reaches no Traefik, so the
    join password is the only access control. Never publish 9001 (supervisord).
    """
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "valheim", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # LoadBalancer: externalTrafficPolicy needs an external type; traffic arrives on
            # the externalIP.
            "type": "LoadBalancer",
            "externalTrafficPolicy": "Local",
            "externalIPs": [ctx["hosts"][ctx["k8s_primary_node"]]["server_ip"]],
            "selector": {"app": "valheim"},
            "allocateLoadBalancerNodePorts": False,
            # Flux owns the allocated value here, so dropping `nodePort` releases it. Dropping an
            # unowned one leaves it in place.
            "ports": [
                {
                    "name": name,
                    "port": port,
                    "targetPort": port,
                    "protocol": "UDP",
                    "nodePort": node_port,
                }
                for name, port, node_port in (
                    ("game", GAME_PORT, 32357),
                    ("query", QUERY_PORT, 32607),
                )
            ],
        },
    }


def mods_init(ctx: Context) -> Manifest:
    """The container that copies the plugins into place, from the image built only with mods."""
    return {
        "name": "mods",
        "image": workload.built_image(ctx, "valheim"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-eu", "-c", INSTALL_MODS],
        "securityContext": workload.hardened_security_context(),
        "resources": workload.container_resources(
            cpu_limit="200m", mem_limit="64Mi", cpu_request="10m", mem_request="16Mi"
        ),
        "volumeMounts": VOLUME_MOUNTS,
    }


def deployment(ctx: Context) -> Manifest:
    server = {
        "name": "valheim",
        "image": ctx["valheim_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"name": "game", "containerPort": GAME_PORT, "protocol": "UDP"},
            {"name": "query", "containerPort": QUERY_PORT, "protocol": "UDP"},
        ],
        "env": [
            {"name": "SERVER_NAME", "value": ctx["valheim_k8s_server_name"]},
            {"name": "WORLD_NAME", "value": ctx["valheim_k8s_world_name"]},
            {"name": "SERVER_PUBLIC", "value": ctx["valheim_k8s_server_public"]},
            {"name": "ADMINLIST_IDS", "value": ctx["valheim_k8s_admin_ids"]},
            {"name": "SERVER_ARGS", "value": ctx["valheim_k8s_server_args"]},
            {"name": "TZ", "value": ctx["tz"]},
            # The image creates plugins and patchers itself. Do not add a
            # PRE_BEPINEX_CONFIG_HOOK `mkdir -p "$plugins_path"`: the variable no longer
            # exists, so it runs `mkdir -p ""` and aborts.
            {"name": "BEPINEX", "value": ctx["valheim_k8s_bepinex"]},
            # Off the backed-up claim: zips share no bytes, so each weekly backup re-uploads
            # them. A sibling of the SteamCMD install: steamcmd only touches server/.
            {"name": "BACKUPS_DIRECTORY", "value": "/opt/valheim/backups"},
            {
                "name": "SERVER_PASS",
                "valueFrom": {
                    "secretKeyRef": {"name": "valheim-env", "key": "SERVER_PASS"}
                },
            },
        ],
        # SYS_NICE: Steam raises its thread priority at startup. SETGID: the container's cron
        # calls initgroups(), which needs it even as root; without it every cron job fails
        # silently (`initgroups(0) failed`).
        "securityContext": workload.hardened_security_context(
            writable_root="steamcmd self-updates the install baked into /opt/steamcmd",
            add=["SYS_NICE", "SETGID"],
        ),
        "volumeMounts": VOLUME_MOUNTS,
        "startupProbe": {
            "exec": PORT_IS_BOUND,
            "periodSeconds": 15,
            # 15 min: the first boot downloads ~1.8 G through SteamCMD before anything binds.
            "failureThreshold": 60,
        },
        "livenessProbe": {
            "exec": PORT_IS_BOUND,
            "periodSeconds": 30,
            "failureThreshold": 4,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["valheim_k8s_cpu_limit"],
            mem_limit=ctx["valheim_k8s_mem_limit"],
            cpu_request=ctx["valheim_k8s_cpu_request"],
            mem_request=ctx["valheim_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "valheim", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: RWO claims deadlock a rolling update, and two servers must never
            # write one world.
            **workload.spec_shell("Recreate"),
            # No `replicas`: deploy.local's Games panel owns the count (ADR-0033), and Flux
            # would reset it.
            "progressDeadlineSeconds": int(ROLLOUT_TIMEOUT.removesuffix("s")),
            "selector": {"matchLabels": {"app": "valheim"}},
            "template": {
                "metadata": {
                    "labels": {"app": "valheim", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Pinned to the VIP-announcing node: with externalTrafficPolicy Local, a
                    # pod on the other node makes the announcer drop LAN traffic while the
                    # pod reports healthy. Moves only with the L2Advertisement nodeSelector.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    **workload.pod_shell("homelab-standard"),
                    **(
                        {"initContainers": [mods_init(ctx)]}
                        if ctx["valheim_k8s_mods"]
                        else {}
                    ),
                    "containers": [server],
                    # Room for the shutdown save instead of SIGKILL at the default 30s.
                    "terminationGracePeriodSeconds": 120,
                    "volumes": [
                        {
                            "name": "valheim-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["valheim_k8s_claim"]
                            },
                        },
                        {
                            "name": "valheim-server",
                            "persistentVolumeClaim": {
                                "claimName": ctx["valheim_k8s_server_claim"]
                            },
                        },
                    ],
                },
            },
        },
    }
