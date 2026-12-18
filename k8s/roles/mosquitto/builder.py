"""mosquitto's manifests: the broker, its config Secret, and its cluster and LAN Services."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

PORT = 1883

BROKER_CONFIG = """\
listener 1883
allow_anonymous false
password_file /mosquitto/config/passwordfile
acl_file /mosquitto/config/aclfile
persistence true
persistence_location /mosquitto/data/
log_dest stdout
"""


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "service.yaml": [
            edge.service(ctx, "mosquitto", PORT, "mqtt"),
            lan_service(ctx),
        ],
    }


def acl(ctx: Context) -> str:
    """The broker's ACL: the shared user reads and writes every topic, the agent user only Z2M's.

    With an `acl_file`, Mosquitto denies every topic a user's block does not name, so the
    shared user's `#` line is what keeps zigbee2mqtt and Home Assistant working.
    """
    return (
        f"user {ctx['mqtt_username']}\n"
        "topic readwrite #\n"
        "\n"
        f"user {ctx['mqtt_agent_username']}\n"
        "topic write zigbee2mqtt/+/set\n"
        "topic write zigbee2mqtt/bridge/request/#\n"
        "topic read zigbee2mqtt/+\n"
        "topic read zigbee2mqtt/bridge/response/#\n"
    )


def config_secret(ctx: Context) -> Manifest:
    # DECIDED: two MQTT users. The shared `mqtt_username` serves zigbee2mqtt and Home
    # Assistant with every topic, because HA's `switch.zigbee2mqtt_bridge_permit_join` writes
    # `zigbee2mqtt/bridge/request/permit_join` and zigbee2mqtt owns the whole tree; an HA ACL
    # would cost an operator UI re-configuration, and a wrong one silently drops every Zigbee
    # entity. `mqtt_agent_username` serves scripts/z2m/set_device_option.sh: it may publish only
    # a device `/set` or a bridge request, and read only device state and bridge responses.
    # Its password reaches Claude sessions as a host-package output
    # (hosts/components/claude-code/component.yml), so no session decrypts secrets/secrets.yml
    # for the shared one (operator ruling on #12602, 2026-12-18).
    # The exposure bound is the fence in netpol-baseline's builder.py:mosquitto:
    # the zigbee2mqtt, home-assistant and blackbox-exporter pods, plus anything from a node's
    # cni0 gateway (any host process or hostNetwork pod). With `netpol_baseline_enforced`
    # false the fence is allow-all, and the mosquitto-lan VIP exposes 1883 to the LAN.
    # Reopen on another MQTT client, a listener the fence does not cover, or the fence
    # running unenforced past a rollback.
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "mosquitto-config", "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        # A Secret, not a ConfigMap, because the password file rides along.
        "stringData": {
            "mosquitto.conf": BROKER_CONFIG,
            # Each stored hash carries no `user:` prefix, so each line is the two keys joined.
            "passwordfile": (
                f"{ctx['mqtt_username']}:{ctx['mqtt_password_hash']}\n"
                f"{ctx['mqtt_agent_username']}:{ctx['mqtt_agent_password_hash']}\n"
            ),
            "aclfile": acl(ctx),
        },
    }


def lan_service(ctx: Context) -> Manifest:
    """The MetalLB Service that gives the broker its LAN address."""
    port = {"name": "mqtt", "port": PORT, "targetPort": PORT}
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {
            "name": "mosquitto-lan",
            "namespace": ctx["k8s_namespace"],
            "annotations": {"metallb.io/loadBalancerIPs": ctx["mosquitto_k8s_lan_ip"]},
        },
        "spec": {
            "type": "LoadBalancer",
            # Preserves the real client address in broker logs.
            "externalTrafficPolicy": "Local",
            "selector": {"app": "mosquitto"},
            "ports": [port],
        },
    }


def deployment(ctx: Context) -> Manifest:
    image = ctx["mosquitto_k8s_image"]
    # The password-file plugin refuses the pwfile on a Secret mount; an init container
    # copies both files into an emptyDir the pod owns.
    config_copy = {
        "name": "config-copy",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "sh",
            "-c",
            # install -m 400: mosquitto refuses a world-readable password or ACL file, and cp
            # would create one.
            "install -m 444 /secret/mosquitto.conf /config/ && "
            "install -m 400 /secret/passwordfile /secret/aclfile /config/",
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {
                "name": "mosquitto-config-secret",
                "mountPath": "/secret",
                "readOnly": True,
            },
            {"name": "mosquitto-config", "mountPath": "/config"},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    container = {
        "name": "mosquitto",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": PORT}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [{"name": "TZ", "value": ctx["tz"]}],
        "volumeMounts": [
            {
                "name": "mosquitto-config",
                "mountPath": "/mosquitto/config",
                "readOnly": True,
            },
            {"name": "mosquitto-data", "mountPath": "/mosquitto/data"},
            # Image declares VOLUME /mosquitto/log; scratch over it keeps the read-only
            # rootfs working.
            {"name": "mosquitto-log", "mountPath": "/mosquitto/log"},
        ],
        # TCP probes: an exec probe would embed the MQTT password in the pod spec, readable
        # via the read-only kubeconfig.
        "readinessProbe": {
            "tcpSocket": {"port": PORT},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": {"port": PORT},
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["mosquitto_k8s_cpu_limit"],
            mem_limit=ctx["mosquitto_k8s_mem_limit"],
            cpu_request=ctx["mosquitto_k8s_cpu_request"],
            mem_request=ctx["mosquitto_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "mosquitto", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # ReadWriteOnce PVC on single-replica Longhorn: a rolling update would deadlock
            # on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "mosquitto"}},
            "template": {
                "metadata": {
                    "labels": {"app": "mosquitto", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Pinned to the VIP-announcing node while the MetalLB L2Advertisement is
                    # pinned to daniel-box: with externalTrafficPolicy Local, a VIP-backed
                    # pod on the other node makes the announcer DROP all forwarded LAN
                    # traffic (the post-boot DNS blackout). DECIDED: permanent posture
                    # (operator 2026-08-14). With ETP Local load-bearing for client IPs,
                    # announcement and placement stay on one node as a unit; this pin only
                    # ever moves together with the L2Advertisement nodeSelector.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], "mosquitto"),
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                    ),
                    "initContainers": [config_copy],
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "mosquitto-config-secret",
                            "secret": {
                                "secretName": "mosquitto-config",
                                # 288 is 0440 in decimal: the YAML-1.1 parser behind kubectl
                                # reads 0o440 as a string.
                                "defaultMode": 288,
                            },
                        },
                        {"name": "mosquitto-config", "emptyDir": {}},
                        {
                            "name": "mosquitto-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["mosquitto_k8s_claim"]
                            },
                        },
                        {"name": "mosquitto-log", "emptyDir": {}},
                    ],
                },
            },
        },
    }
