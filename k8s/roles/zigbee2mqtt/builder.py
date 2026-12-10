"""zigbee2mqtt's manifests: the bridge, its config Secret, and the entry's Service and routes."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

PORT = 8080
MQTT_PORT = 1883

# An MQTT 3.1.1 CONNECT with no credentials, as the octal escapes `printf` takes.
ANONYMOUS_CONNECT = r"\020\024\000\004MQTT\004\002\000\074\000\010z2m-wait"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "config-secret.yaml": [config_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }


def config_secret(ctx: Context) -> Manifest:
    """The Secret that holds `configuration.yaml`.

    A Secret because the file embeds the MQTT password and the pinned Zigbee network key.
    The file sets the broker to `zigbee2mqtt_k8s_mqtt_broker`: in-cluster the broker is the
    Service name, not the LAN VIP. The `config-install` init container copies it into the
    data claim on every pod start. z2m requires `configuration.yaml` beside its data, and
    the copy keeps the repo as the source of truth: a frontend edit does not survive a
    restart.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": "zigbee2mqtt-config", "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": {
            "configuration.yaml": payload(ctx, "config/configuration.yaml.j2")
        },
    }


def broker_wait_command(broker: str) -> str:
    """The shell line that returns once `broker` answers an MQTT CONNECT with a CONNACK."""
    return (
        f"timeout 180 sh -c \"until printf '{ANONYMOUS_CONNECT}' "
        f"| timeout 3 nc {broker} {MQTT_PORT} | head -c 1 | od -An -tx1 "
        f"| grep -qx ' 20'; do echo 'waiting for a CONNACK from {broker}:{MQTT_PORT}'; "
        'sleep 2; done"'
    )


def deployment(ctx: Context) -> Manifest:
    init_image = ctx["zigbee2mqtt_k8s_init_image"]
    # Reinstalls the rendered configuration.yaml on every start; the rest of the data dir is
    # z2m's own.
    config_install = {
        "name": "config-install",
        "image": init_image,
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "sh",
            "-c",
            "install -m 640 /secret/configuration.yaml /data/configuration.yaml",
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {
                "name": "zigbee2mqtt-config-secret",
                "mountPath": "/secret",
                "readOnly": True,
            },
            {"name": "zigbee2mqtt-data", "mountPath": "/data"},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    # DECIDED: z2m starts only once mosquitto answers an MQTT CONNECT (#8586). A TCP wait
    # passes a broker that accepts the port but sends no CONNACK yet, and z2m exits on
    # that too. The CONNECT is anonymous: mosquitto refuses it with CONNACK code 5, and
    # any CONNACK (first byte 0x20) proves the broker is serving, so no credential sits in
    # the pod spec. After 180 s the init container fails into kubelet's backoff, where the
    # pod shows Init:CrashLoopBackOff instead of hanging unseen.
    broker_wait = {
        "name": "mqtt-broker-wait",
        "image": init_image,
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "sh",
            "-c",
            broker_wait_command(ctx["zigbee2mqtt_k8s_mqtt_broker"]),
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="32Mi", cpu_request="10m", mem_request="8Mi"
        ),
    }
    bridge = {
        "name": "zigbee2mqtt",
        "image": ctx["zigbee2mqtt_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": PORT}],
        # Every persisted path resolves under the data mount.
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            # DECIDED: Z2M's in-process watchdog absorbs a coordinator socket reset (#8322).
            # The SLZB drops the TCP link with `read ECONNRESET` and accepts a reconnect 2 s
            # later, so a 3 s in-process restart replaces a container restart. The delays
            # (minutes) sum to 48 s, inside the liveness window (3 x 30 s): the frontend is
            # down while the watchdog waits, so a longer list would only end in a kubelet
            # kill. A coordinator gone for minutes exhausts the list, and the container
            # exits into kubelet's backoff and the crash-loop alert. Liveness stays because
            # it is the only hang detection this pod has. The watchdog arms only after the
            # first successful start; the mqtt-broker-wait init container covers a broker
            # not ready at boot.
            {"name": "Z2M_WATCHDOG", "value": "0.05,0.25,0.5"},
        ],
        "volumeMounts": [
            {"name": "zigbee2mqtt-data", "mountPath": "/app/data"},
            # z2m's rotating logs; appending logs churn blocks every night.
            {"name": "zigbee2mqtt-log", "mountPath": "/app/data/log"},
        ],
        # Z2M takes a moment to connect to the coordinator before the frontend serves.
        "readinessProbe": {
            "httpGet": {"path": "/", "port": PORT},
            "initialDelaySeconds": 15,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": {"path": "/", "port": PORT},
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["zigbee2mqtt_k8s_cpu_limit"],
            mem_limit=ctx["zigbee2mqtt_k8s_mem_limit"],
            cpu_request=ctx["zigbee2mqtt_k8s_cpu_request"],
            mem_request=ctx["zigbee2mqtt_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "zigbee2mqtt", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: the RWO PVC deadlocks a rolling update, and the SLZB coordinator
            # accepts ONE client.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "zigbee2mqtt"}},
            "template": {
                "metadata": {
                    "labels": {"app": "zigbee2mqtt", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # Pinned with the home-critical chain to the VIP node; see
                    # home-assistant's DECIDED marker.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], "zigbee2mqtt"),
                        run_as_user=ctx["puid"],
                        run_as_group=ctx["pgid"],
                        fs_group=ctx["pgid"],
                    ),
                    "initContainers": [config_install, broker_wait],
                    "containers": [bridge],
                    "volumes": [
                        {
                            "name": "zigbee2mqtt-config-secret",
                            "secret": {"secretName": "zigbee2mqtt-config"},
                        },
                        {
                            "name": "zigbee2mqtt-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["zigbee2mqtt_k8s_claim"]
                            },
                        },
                        {"name": "zigbee2mqtt-log", "emptyDir": {}},
                    ],
                },
            },
        },
    }
