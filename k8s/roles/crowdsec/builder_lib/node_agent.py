"""The node-agent DaemonSet: one log-parsing agent per node, reporting to the LAPI."""

from renderer.builders import workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

from .engine import SEED_RESOURCES

AGENT_CONFIG_INSTALL = (
    "install -m 644 /seed-acquis/acquis.yaml /etc/crowdsec/"
    " && install -d /etc/crowdsec/parsers/s02-enrich"
    " && install -m 644 /seed/whitelist.yaml /seed/trusted-remote-whitelist.yaml"
    " /etc/crowdsec/parsers/s02-enrich/"
)

WAIT_FOR_LAPI = """\
i=0; until nc -z crowdsec %s; do
  i=$((i+1));
  [ "$i" -ge 60 ] && echo "LAPI still unreachable after 120s" >&2 && exit 1;
  sleep 2;
done; echo "LAPI reachable after $((i*2))s\""""


def node_agent_acquis(ctx: Context) -> Manifest:
    """The agents' `acquis.yaml`, from `templates/config/node-agent-acquis.yaml.j2`."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "crowdsec-node-agent-acquis",
            "namespace": ctx["k8s_namespace"],
        },
        "data": {"acquis.yaml": payload(ctx, "config/node-agent-acquis.yaml.j2")},
    }


def node_agent_daemonset(ctx: Context) -> Manifest:
    image = workload.built_image(ctx, "crowdsec")
    port = ctx["crowdsec_k8s_lapi_port"]
    return {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "crowdsec-node-agent", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "selector": {"matchLabels": {"app": "crowdsec-node-agent"}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": "crowdsec-node-agent",
                        "netpol-baseline": "enforced",
                    }
                },
                "spec": {
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], "crowdsec")
                    ),
                    "initContainers": [
                        {
                            "name": "config-install",
                            "image": image,
                            "imagePullPolicy": "IfNotPresent",
                            "command": ["/bin/sh", "-c", AGENT_CONFIG_INSTALL],
                            "securityContext": workload.hardened_security_context(),
                            "volumeMounts": [
                                {
                                    "name": "crowdsec-acquis",
                                    "mountPath": "/seed-acquis",
                                    "readOnly": True,
                                },
                                {
                                    "name": "crowdsec-secret",
                                    "mountPath": "/seed",
                                    "readOnly": True,
                                },
                                {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
                            ],
                            "resources": SEED_RESOURCES,
                        },
                        wait_for_lapi(image, port),
                    ],
                    "containers": [agent(ctx)],
                    "volumes": agent_volumes(),
                },
            },
        },
    }


def wait_for_lapi(image: str, port: int) -> Manifest:
    """The init container that holds the agent until the LAPI answers.

    The entrypoint exits FATAL when the LAPI is unreachable and has no retry, so the weekly
    node reboot racing the LAPI pod leaves auth.log unparsed through crash-backoff. The
    wait is bounded, 60 x 2s: a LAPI down for two minutes still fails the init container,
    so this never masks a dead LAPI. The retry also absorbs kube-router's source-pod lookup
    lagging pod creation.
    """
    return {
        "name": "wait-for-lapi",
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", WAIT_FOR_LAPI % port],
        "securityContext": workload.hardened_security_context(),
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="32Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def agent(ctx: Context) -> Manifest:
    """The `crowdsec-agent` container.

    Each node gets its own machine name: two pods sharing one would fight over its
    heartbeat, so `crowdsec_k8s_node_agent_machines` must list every node. It is root
    because auth.log is 640 syslog:adm on the host, and nothing here writes it.
    """
    return {
        "name": "crowdsec-agent",
        "image": workload.built_image(ctx, "crowdsec"),
        "imagePullPolicy": "IfNotPresent",
        "env": [
            {"name": "TZ", "value": str(ctx["tz"])},
            {"name": "DISABLE_LOCAL_API", "value": "true"},
            {
                "name": "LOCAL_API_URL",
                "value": f"http://crowdsec:{ctx['crowdsec_k8s_lapi_port']}",
            },
            {
                "name": "NODE_NAME",
                "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}},
            },
            {"name": "AGENT_USERNAME", "value": "k8s-node-agent-$(NODE_NAME)"},
            workload.secret_env("AGENT_PASSWORD", "crowdsec-env", "AGENT_PASSWORD"),
            {
                "name": "COLLECTIONS",
                "value": str(ctx["crowdsec_k8s_node_agent_collections"]),
            },
        ],
        "securityContext": workload.hardened_security_context(add=["DAC_READ_SEARCH"]),
        "ports": [{"name": "metrics", "containerPort": 6060}],
        "volumeMounts": [
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
            # Hub datafiles re-download on start; the sqlite DB lives only in the LAPI pod.
            {"name": "crowdsec-data", "mountPath": "/var/lib/crowdsec/data"},
            {"name": "crowdsec-host-logs", "mountPath": "/var/log", "readOnly": True},
            {"name": "crowdsec-tmp", "mountPath": "/tmp"},
        ],
        "livenessProbe": {
            "exec": {"command": ["cscli", "lapi", "status"]},
            "initialDelaySeconds": 30,
            "periodSeconds": 60,
            "timeoutSeconds": 15,
        },
        "resources": workload.container_resources(
            cpu_limit="1", mem_limit="512Mi", cpu_request="50m", mem_request="192Mi"
        ),
    }


def agent_volumes() -> list[Manifest]:
    return [
        {
            "name": "crowdsec-acquis",
            "configMap": {"name": "crowdsec-node-agent-acquis"},
        },
        {"name": "crowdsec-secret", "secret": {"secretName": "crowdsec-config"}},
        {"name": "crowdsec-etc", "emptyDir": {}},
        {"name": "crowdsec-data", "emptyDir": {}},
        {
            "name": "crowdsec-host-logs",
            "hostPath": {"path": "/var/log", "type": "Directory"},
        },
        {"name": "crowdsec-tmp", "emptyDir": {}},
    ]
