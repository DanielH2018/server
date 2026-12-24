"""The CrowdSec log-parsing agent that rides inside an application pod.

The agent touches three lists of the host pod's spec, so it is three functions: the init
containers that seed its `/etc/crowdsec` and data directory, the sidecar, and the volumes
the four share. The host role places each in its own pod spec and writes the
`<app>-crowdsec` Secret, which carries `AGENT_PASSWORD`, `acquis.yaml` and the three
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


def _seed(
    ctx: Context, name: str, script: str, security: Manifest, mounts: list[Manifest]
) -> Manifest:
    return {
        "name": name,
        "image": ctx["crowdsec_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", script],
        "securityContext": security,
        "volumeMounts": mounts,
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def _root(add: list[str]) -> Manifest:
    """A root container's `securityContext`, with ALL dropped and `add` put back.

    Root with ALL dropped cannot read another uid's files or chown its own, so each caller
    names the capability its copy needs. DAC_READ_SEARCH is the read half of root's
    permission-bit override; neither caller needs the write half, because each writes into
    an emptyDir that is root-owned and empty until it runs.
    """
    return {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "runAsUser": 0,
        "capabilities": {"add": add, "drop": ["ALL"]},
    }


def init_containers(ctx: Context, log: AgentLog, uid: int, gid: int) -> list[Manifest]:
    """The three containers that seed the agent, in the order they must run: hub, config, data.

    Each exits 0 on a partial copy, except the config seed on an rsync status other than
    23. A host pod rolls under Recreate, so a failed init container is an outage of the
    host app, where a partial copy costs one parser.

    Args:
        ctx: The host role's render context.
        log: The host app's log. The config seed creates the file, owned by the pod uid, so
            the app can write it and the agent finds it at start.
        uid: The pod uid, which the hub tree is handed to: the agent's entrypoint writes
            into it on every start.
        gid: The pod gid.
    """
    # First: the staged hub tree is root-only, so the config seed's rsync, which runs as the
    # pod uid, never copies it, and creates a directory here that root could not then write.
    hub = (
        "mkdir -p /etc/crowdsec/hub && "
        "cp -a /staging/etc/crowdsec/hub/. /etc/crowdsec/hub/ && "
        f"chown -R {uid}:{gid} /etc/crowdsec/hub && "
        "chmod -R a+rX,u+w /etc/crowdsec/hub || "
        'echo "hub stage incomplete" >&2; exit 0'
    )
    # The rsync is the image entrypoint's own first-start step. The seeds install after it,
    # so they win.
    # DECIDED: tolerate exit 23 only, never `|| true`. This moves the failure from a
    # sidecar restart to a failed init container, and both host pods roll under
    # Recreate — the old pod is already gone, so a non-23 rsync failure takes the edge or
    # SSO down rather than costing one restart. Exit 23 alone is safe because the files
    # it skips are the LAPI and online credentials, which the agent regenerates (`cscli
    # lapi register`) on start regardless; any OTHER rsync status is a real seed failure
    # and must fail the pod rather than start an agent with a half-populated config.
    config = (
        "(rsync -a --ignore-existing /staging/etc/crowdsec/* /etc/crowdsec "
        '|| [ "$?" -eq 23 ]) && '
        "install -m 644 /seed/acquis.yaml /etc/crowdsec/ && "
        "install -d /etc/crowdsec/parsers/s02-enrich && "
        "install -m 644 /seed/whitelist.yaml /seed/trusted-remote-whitelist.yaml "
        "/seed/authenticated-app-whitelist.yaml "
        "/etc/crowdsec/parsers/s02-enrich/ && "
        f"install -m 640 /dev/null {log.directory}/{log.file}"
    )
    # Copied world-readable, per file: the entrypoint symlinks the image's 0600 datafiles,
    # which the non-root agent cannot read through, and skips a name that already exists.
    data = (
        "for f in /staging/var/lib/crowdsec/data/*; do "
        '[ -f "$f" ] || continue; '
        'case "${f##*/}" in crowdsec.db*) continue ;; esac; '
        'install -m 644 "$f" /var/lib/crowdsec/data/ || '
        'echo "skipped ${f##*/}" >&2; '
        "done; exit 0"
    )
    etc = {"name": "crowdsec-etc", "mountPath": "/etc/crowdsec"}
    return [
        _seed(
            ctx, "crowdsec-hub-install", hub, _root(["CHOWN", "DAC_READ_SEARCH"]), [etc]
        ),
        _seed(
            ctx,
            "crowdsec-config-install",
            config,
            # The pod uid, not root: it creates the log file the app must then write.
            workload.hardened_security_context(non_root=True),
            [
                {"name": "crowdsec-secret", "mountPath": "/seed", "readOnly": True},
                etc,
                {"name": log.volume, "mountPath": log.directory},
            ],
        ),
        _seed(
            ctx,
            "crowdsec-data-install",
            data,
            _root(["DAC_READ_SEARCH"]),
            [{"name": "crowdsec-data", "mountPath": "/var/lib/crowdsec/data"}],
        ),
    ]


# The image's entrypoint, run again after each exit, so a failed start leaves the container
# Running. `$x` and never `${x}`: Flux substitutes the braced form.
#
# The trap is what ends the container: a shell that is PID 1 ignores a TERM it does not handle,
# and each Recreate roll would then wait out the grace period with the host app down. It reads
# `$!`, because a TERM can land before a variable holding the new process's ID is assigned.
_KEEP_RUNNING = """\
trap 'kill $! 2>/dev/null; wait $!; exit 0' TERM INT
while true; do
  /bin/bash /docker_start.sh &
  wait $!
  echo "crowdsec-agent exited $?, starting it again in 30s" >&2
  sleep 30 &
  wait $!
done
"""


def sidecar(
    ctx: Context,
    app: str,
    log: AgentLog,
    collections: str,
    resources: Manifest,
    parsers: str = "",
) -> Manifest:
    """The agent container: it tails `log` and ships signals to the in-cluster LAPI.

    A container that is not Running is not Ready, with or without a readinessProbe, and one such
    container takes the host app out of its Service. So the agent restarts inside its container,
    and carries no probe. A livenessProbe on `cscli lapi status` tests the engine, not the
    agent, so an engine outage would stop this container again and again.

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
        "image": ctx["crowdsec_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/bash", "-c", _KEEP_RUNNING],
        "env": env,
        # The pod uid, not root: root with ALL dropped cannot write the tree the init
        # containers hand to the pod uid.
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
