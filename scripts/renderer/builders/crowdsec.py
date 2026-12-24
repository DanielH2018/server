"""The CrowdSec log-parsing agent that rides inside an application pod.

The agent touches three lists of the host pod's spec, so it is three functions: the init
container that seeds its `/etc/crowdsec`, the sidecar, and the volumes the two share. The host
role places each in its own pod spec, names `crowdsec` in its `image_builder_uses`, and writes
the `<app>-crowdsec` Secret, which carries `AGENT_PASSWORD`, `acquis.yaml` and the three
whitelist parsers.

DECIDED: the Secret stays a per-app shape in each host role rather than a shared one (#4088).
The two copies differ in the log path, the `type` label and traefik's bouncer key, so a
shared shape would take three arguments to save roughly ten lines.

`docs/edge/crowdsec-waf-record.md` has what a third protected app takes.
"""

from dataclasses import dataclass

from renderer.builders import workload
from renderer.builders.role import Context, Manifest


@dataclass(frozen=True)
class AgentLog:
    """The log the host app writes and the agent tails.

    Attributes:
        volume: The emptyDir both containers mount.
        directory: Where both mount it.
        file: The file name under `directory` that `acquis.yaml` names.
    """

    volume: str
    directory: str
    file: str


def config_install(ctx: Context, log: AgentLog) -> Manifest:
    """The init container that seeds the agent's `/etc/crowdsec` and creates the host app's log.

    The seeds land before `/crowdsec_start.sh` copies the image's own config, which leaves an
    existing file alone, so they win.

    Args:
        ctx: The host role's render context.
        log: The host app's log. The container creates the file, owned by the pod uid, so the
            app can write it and the agent finds it at start.
    """
    script = (
        "install -m 644 /seed/acquis.yaml /etc/crowdsec/ && "
        "install -d /etc/crowdsec/parsers/s02-enrich && "
        "install -m 644 /seed/whitelist.yaml /seed/trusted-remote-whitelist.yaml "
        "/seed/authenticated-app-whitelist.yaml "
        "/etc/crowdsec/parsers/s02-enrich/ && "
        f"install -m 640 /dev/null {log.directory}/{log.file}"
    )
    return {
        "name": "crowdsec-config-install",
        "image": workload.built_image(ctx, "crowdsec"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", script],
        # The pod uid, not root: it creates the log file the app must then write.
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "crowdsec-secret", "mountPath": "/seed", "readOnly": True},
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
            {"name": log.volume, "mountPath": log.directory},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def sidecar(
    ctx: Context,
    app: str,
    log: AgentLog,
    collections: str,
    resources: Manifest,
    parsers: str = "",
) -> Manifest:
    """The agent container: it tails `log` and ships signals to the in-cluster LAPI.

    The agent restarts inside its container (`workload.restart_in_place`), so an agent that keeps
    failing leaves the host app in its Service, and it carries no probe. A livenessProbe on
    `cscli lapi status` tests the engine, not the agent, so an engine outage would stop this
    container again and again.

    `ScrapeTargetDown` on the job `crowdsec-<app>-agent` reports an agent that stays down. The
    container's restart count does not.

    Args:
        ctx: The host role's render context.
        app: The host workload's name. It names the `<app>-crowdsec` Secret and selects the
            agent's machine from `crowdsec_k8s_sidecar_agents`.
        log: The host app's log.
        collections: The hub collections the agent installs.
        resources: The container's `resources`.
        parsers: The hub parsers the agent installs on top, as its `PARSERS` env. Empty
            writes no such env.
    """
    env = [
        {"name": "TZ", "value": ctx["tz"]},
        {"name": "DISABLE_LOCAL_API", "value": "true"},
        {
            "name": "LOCAL_API_URL",
            "value": f"http://crowdsec:{ctx['crowdsec_k8s_lapi_port']}",
        },
        # The crowdsec role registers this machine on the LAPI from the same map.
        {"name": "AGENT_USERNAME", "value": ctx["crowdsec_k8s_sidecar_agents"][app]},
        {
            "name": "AGENT_PASSWORD",
            "valueFrom": {
                "secretKeyRef": {"name": f"{app}-crowdsec", "key": "AGENT_PASSWORD"}
            },
        },
        {"name": "COLLECTIONS", "value": collections},
    ]
    if parsers:
        env.append({"name": "PARSERS", "value": parsers})
    return {
        "name": "crowdsec-agent",
        "image": workload.built_image(ctx, "crowdsec"),
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "/bin/bash",
            "-c",
            workload.restart_in_place("crowdsec-agent", "/bin/bash /crowdsec_start.sh"),
        ],
        "env": env,
        # The pod uid, not root: root with ALL dropped cannot write the tree the init
        # container seeds as the pod uid.
        "securityContext": workload.hardened_security_context(non_root=True),
        # Declared so Prometheus finds it: pod-role discovery emits a target per declared port.
        "ports": [{"name": "cs-metrics", "containerPort": 6060}],
        "volumeMounts": [
            {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"},
            # The entrypoint refuses to start without a volume here.
            {"name": "crowdsec-data", "mountPath": "/var/lib/crowdsec/data"},
            {"name": log.volume, "mountPath": log.directory, "readOnly": True},
            {"name": "crowdsec-agent-tmp", "mountPath": "/tmp"},
        ],
        "resources": resources,
    }


def volumes(app: str) -> list[Manifest]:
    """The `<app>-crowdsec` Secret and the agent's three scratch volumes."""
    return [
        {
            "name": "crowdsec-secret",
            # 0440: the kubelet owns secret files as root:fsGroup, so the pod uid reads
            # them through the group bit.
            "secret": {"secretName": f"{app}-crowdsec", "defaultMode": 0o440},
        },
        {"name": "crowdsec-etc", "emptyDir": {}},
        {"name": "crowdsec-data", "emptyDir": {}},
        # DECIDED: `crowdsec-agent-tmp` in every host pod (#3741). Authelia's copy called it
        # `crowdsec-tmp`; the longer name says which container mounts it, in a pod where the
        # app has a /tmp volume of its own, and it stays distinct from the node-agent
        # DaemonSet's `crowdsec-tmp`.
        {"name": "crowdsec-agent-tmp", "emptyDir": {}},
    ]
