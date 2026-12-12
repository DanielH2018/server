"""wg-easy's manifests: the WireGuard server, its admin UI's Service and routes, and the UDP door."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

NAME = "wg-easy"
INIT_RESOURCES = workload.container_resources(
    cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "service.yaml": [
            edge.service(ctx, NAME, ctx["container_item"]["port"], port_name="web"),
            udp_service(ctx),
        ],
    }


def udp_service(ctx: Context) -> Manifest:
    """The WireGuard port on the primary node's own address.

    The router's 51820/udp forward targets the device daniel-box, and the Local policy lets
    the pod see real client addresses. `type: LoadBalancer`, because externalTrafficPolicy
    needs an external type; traffic arrives through the externalIP.
    """
    port = ctx["container_item"]["udp_port"]
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": f"{NAME}-udp", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "type": "LoadBalancer",
            "externalTrafficPolicy": "Local",
            "externalIPs": [ctx["hosts"][ctx["k8s_primary_node"]]["server_ip"]],
            "selector": {"app": NAME},
            "ports": [
                {
                    "name": "wireguard",
                    "port": port,
                    "targetPort": port,
                    "protocol": "UDP",
                }
            ],
        },
    }


def config_chown(ctx: Context) -> Manifest:
    """The init container that hands the seeded config to uid 0.

    Seeded files arrive uid-1000, and root without DAC_OVERRIDE cannot read them: wg-easy
    would then generate a new keypair and invalidate every client. CAP_CHOWN lets the init
    chown to uid 0.
    """
    return {
        "name": "config-chown",
        "image": ctx["wg_easy_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["chown", "-R", "0:0", "/etc/wireguard"],
        "securityContext": workload.hardened_security_context(add=["CHOWN"]),
        "volumeMounts": [{"name": "wg-easy-config", "mountPath": "/etc/wireguard"}],
        "resources": INIT_RESOURCES,
    }


def peer_cluster_drop(ctx: Context) -> Manifest:
    """The init container that keeps WireGuard peers out of the pod and service networks.

    The server MASQUERADEs peer traffic out of this pod (`ip_forward`), so without these
    rules a peer arrives at any ClusterIP or pod IP as the wg-easy pod and reaches every
    backend that no ingress NetworkPolicy fences, skipping the Authelia gate on its route.
    Peers keep the LAN: SSH to the nodes and the Pi (the way back in), and the Traefik and
    DNS VIPs, which are LAN addresses that kube-proxy DNATs in the HOST netns, after this
    pod's FORWARD chain has already passed them.
    """
    script = "".join(
        f"iptables -C FORWARD -i wg0 -d {cidr} -j DROP 2>/dev/null"
        f" || iptables -I FORWARD 1 -i wg0 -d {cidr} -j DROP\n"
        for cidr in (ctx["k3s_pod_cidr"], ctx["k3s_service_cidr"])
    )
    # DECIDED: a one-shot init container, not a re-asserting sidecar. v15 keeps PostUp in
    # its SQLite DB (no env override), and upstream v15.4.0's default PostUp APPENDS
    # `-A FORWARD -i wg0 -j ACCEPT` (migration 0001) while PostDown deletes exactly those
    # rules; its firewall step (src/server/utils/firewall.ts) only ever touches the
    # WG_CLIENTS chain and its jump. So a DROP inserted at position 1 before wg-easy starts
    # stays above the ACCEPT through startup, a container restart (the pod netns survives
    # it) and the UI's Restart Interface; a pod recreate reruns this. Same image as the
    # main container on purpose: it selects iptables-legacy via update-alternatives, and
    # another image could write the rules into the nft tables wg-quick never reads.
    # Enabling per-client filtering in the UI inserts the WG_CLIENTS jump ABOVE these rules.
    return {
        "name": "peer-cluster-drop",
        "image": ctx["wg_easy_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-ec", script + "iptables -S FORWARD\n"],
        # NET_RAW because iptables-legacy opens a raw socket; NET_ADMIN to write the table.
        "securityContext": workload.hardened_security_context(
            add=["NET_ADMIN", "NET_RAW"]
        ),
        # iptables-legacy takes /run/xtables.lock and exits when it cannot create it.
        "volumeMounts": [{"name": "wg-easy-run", "mountPath": "/run"}],
        "resources": INIT_RESOURCES,
    }


def server(ctx: Context) -> Manifest:
    """The wg-easy container: the WireGuard interface and the admin UI.

    v15 reads almost no environment: the endpoint hostname, the UDP port, the keepalive and
    the client DNS live in the app's own SQLite DB, set through the Admin Panel.
    `container_item.default_dns` records what the client DNS should be; nothing renders it.
    """
    port = ctx["container_item"]["port"]
    return {
        "name": NAME,
        "image": ctx["wg_easy_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": ctx["container_item"]["udp_port"], "protocol": "UDP"},
            {"containerPort": port, "protocol": "TCP"},
        ],
        "env": [
            # Plain HTTP from Traefik is refused by v15 without INSECURE; the public route
            # stays https.
            {"name": "INSECURE", "value": "true"},
            # IPv6 off: the kubelet allow-list excludes net.ipv6.* on purpose, and widening
            # it restarts both nodes. The UI still shows unrouted IPv6 addresses; the CLI
            # overrides this, so check new peer configs.
            {"name": "DISABLE_IPV6", "value": "true"},
        ],
        # NET_RAW is carried over from v14 and is a candidate to drop once v15 is proven.
        # No SYS_MODULE: the wireguard module loads on the host, and /lib/modules is
        # read-only.
        "securityContext": workload.hardened_security_context(
            add=["NET_ADMIN", "NET_RAW"]
        ),
        "volumeMounts": [
            {"name": "wg-easy-config", "mountPath": "/etc/wireguard"},
            # PostUp's iptables takes /run/xtables.lock; node and SQLite spill temp files
            # to /tmp.
            {"name": "wg-easy-run", "mountPath": "/run"},
            {"name": "wg-easy-tmp", "mountPath": "/tmp"},
            # Read-only view for v15's wireguard module check; the host loads it, so
            # SYS_MODULE stays dropped.
            {"name": "host-lib-modules", "mountPath": "/lib/modules", "readOnly": True},
        ],
        # TCP on the admin UI proves the app is up; the wg interface has no cheap in-pod
        # probe.
        "readinessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["wg_easy_k8s_cpu_limit"],
            mem_limit=ctx["wg_easy_k8s_mem_limit"],
            cpu_request=ctx["wg_easy_k8s_cpu_request"],
            mem_request=ctx["wg_easy_k8s_mem_request"],
        ),
    }


def deployment(ctx: Context) -> Manifest:
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # ReadWriteOnce PVC on single-replica Longhorn: a rolling update would deadlock
            # on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    # Pinned to the VIP node: with ETP Local a pod elsewhere black-holes UDP
                    # 51820 while healthy. Moves only with the L2Advertisement
                    # nodeSelector; this is the remote-access path.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    # Tier 1, not tier 4: evicting the remote-access path removes the way
                    # back in to fix the pressure.
                    **workload.pod_shell(tier_priority_class(ctx["services"], NAME)),
                    # /proc/sys is read-only in a pod: sysctls go in the spec, admitted by
                    # the kubelet allow-list. src_valid_mark is pre-set so wg-quick skips
                    # its own doomed write.
                    "securityContext": {
                        "sysctls": [
                            {"name": "net.ipv4.ip_forward", "value": "1"},
                            {"name": "net.ipv4.conf.all.src_valid_mark", "value": "1"},
                        ]
                    },
                    "initContainers": [config_chown(ctx), peer_cluster_drop(ctx)],
                    "containers": [server(ctx)],
                    "volumes": [
                        {
                            "name": "wg-easy-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["wg_easy_k8s_claim"]
                            },
                        },
                        {
                            "name": "host-lib-modules",
                            "hostPath": {"path": "/lib/modules", "type": "Directory"},
                        },
                        {"name": "wg-easy-run", "emptyDir": {}},
                        {"name": "wg-easy-tmp", "emptyDir": {}},
                    ],
                },
            },
        },
    }
