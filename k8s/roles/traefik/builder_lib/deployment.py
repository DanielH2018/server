"""traefik's Deployment: the edge container, its CrowdSec agent and the access-log rotator."""

from lib.guard_jinja_env import ansible_bool
from renderer.builders import crowdsec, workload
from renderer.builders.payload import payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

from .configs import LOG_DIRECTORY, LOG_FILE

LOG = crowdsec.AgentLog("traefik-logs", LOG_DIRECTORY, LOG_FILE)


def _mount(name: str, path: str, read_only: bool = False) -> Manifest:
    mount = {"name": name, "mountPath": path}
    return {**mount, "readOnly": True} if read_only else mount


def _fix_acme_permissions(ctx: Context) -> Manifest:
    return {
        "name": "fix-acme-permissions",
        "image": ctx["traefik_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": [
            "/bin/sh",
            "-c",
            "touch /data/acme.json && chmod 600 /data/acme.json",
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [_mount("traefik-acme", "/data")],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def _startup_probe() -> Manifest:
    """The probe that proves this pod built a routing table, which `/ping` does not.

    `/ping` answers 200 from the moment the process is up. If the boot-time download of the
    bouncer plugin times out, the `crowdsec` Middleware the https entrypoint names resolves to
    "invalid middleware type", every router on that entrypoint is rejected, and the pod sits
    Ready serving 404. Traefik does not retry that download.

    The target is the `traefik-edge-selfcheck` route: a router on the https entrypoint backed
    by `ping@internal`, so it carries the crowdsec middleware chain but depends on no other
    workload. Plugin missing: the router is rejected with all the others, the probe reads 404,
    kubelet restarts the container, and the restart re-downloads. A download that keeps
    failing shows as CrashLoopBackOff rather than a green pod.

    A startupProbe rather than a liveness one: it is scoped to boot, when the download
    happens, so a steady-state wobble in CrowdSec can never restart-loop the edge. It also
    suppresses the readiness probe until it passes, which keeps a routerless Traefik out of
    the Service.
    """
    return {
        "httpGet": {
            "path": "/.well-known/traefik-edge-selfcheck",
            "port": "https",
            "scheme": "HTTPS",
        },
        # DECIDED: the shared emptyDir does not need clearing between container starts (#1345).
        # A failing startupProbe restarts the CONTAINER, so /plugins-storage is the same
        # emptyDir on every retry. Traefik clears the sources tree at every process start and
        # re-requests the archive on every install, so a stale or partial archive cannot
        # short-circuit recovery. This role's CLAUDE.md has the evidence.
        #
        # 3 minutes of tolerance (36 x 5s). The download takes ~1s when plugins.traefik.io
        # answers, and the bouncer's own updateMaxFailure: 5 gives roughly 6 minutes before
        # a dead LAPI turns into a blanket 403, so this window closes well inside the one
        # case where a healthy edge could still fail the probe.
        "periodSeconds": 5,
        "failureThreshold": 36,
        # 3s, not 1s: each attempt is a full TLS handshake plus the middleware chain, and 1s can
        # expire on a healthy cold-booting Traefik, burning all attempts.
        "timeoutSeconds": 3,
    }


def _edge_container(
    ctx: Context, acme: bool, crowdsec_on: bool, gate: bool
) -> Manifest:
    mounts = [_mount("traefik-config", "/config", True)]
    if gate:
        mounts.append(_mount("traefik-livesync-gate", "/etc/traefik-file", True))
    # Not /run/secrets: it holds the ServiceAccount token, and a Secret mount over it stops
    # runc.
    if acme:
        mounts.append(_mount("traefik-cloudflare", "/secrets", True))
    if crowdsec_on:
        mounts += [
            _mount("crowdsec-key", "/secrets/crowdsec", True),
            # Traefik resolves ./plugins-local/src/<moduleName>/ against its working directory, /.
            _mount("cloudflare-realip-plugin", "/plugins-local", True),
        ]
    if acme:
        mounts.append(_mount("traefik-acme", "/data"))
    mounts += [
        # Shared with the crowdsec-agent sidecar, which tails access.log.
        _mount("traefik-logs", LOG_DIRECTORY),
        # Plugin download dir: with a read-only rootfs Traefik cannot mkdir it and silently
        # DISABLES plugins, so the crowdsec Middleware never exists and its routers 404.
        _mount("traefik-plugins-storage", "/plugins-storage"),
        _mount("traefik-tmp", "/tmp"),
    ]
    container: Manifest = {
        "name": "traefik",
        "image": ctx["traefik_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": ["--configFile=/config/traefik.yml"],
        "ports": [
            {"name": "http", "containerPort": ctx["traefik_k8s_http_port"]},
            {"name": "https", "containerPort": ctx["traefik_k8s_https_port"]},
            {"name": "ping", "containerPort": ctx["traefik_k8s_ping_port"]},
        ],
    }
    if acme:
        # The whole env key is gated: an empty env parses as null, which the API server rejects.
        container["env"] = [
            # Not sensitive — the token itself is file-mounted.
            {"name": "CF_API_EMAIL", "value": ctx["email"]},
            {"name": "CF_DNS_API_TOKEN_FILE", "value": "/secrets/cf_dns_token"},
        ]
    container["securityContext"] = workload.hardened_security_context(non_root=True)
    container["volumeMounts"] = mounts
    if crowdsec_on:
        container["startupProbe"] = _startup_probe()
    container["readinessProbe"] = {
        "httpGet": {"path": "/ping", "port": "ping"},
        "initialDelaySeconds": 5,
        "periodSeconds": 10,
    }
    container["livenessProbe"] = {
        "httpGet": {"path": "/ping", "port": "ping"},
        "initialDelaySeconds": 15,
        "periodSeconds": 30,
    }
    container["resources"] = workload.container_resources(
        cpu_limit=ctx["traefik_k8s_cpu_limit"],
        mem_limit=ctx["traefik_k8s_mem_limit"],
        cpu_request=ctx["traefik_k8s_cpu_request"],
        mem_request=ctx["traefik_k8s_mem_request"],
    )
    return container


def _agent_sidecar(ctx: Context) -> Manifest:
    return crowdsec.sidecar(
        ctx,
        "traefik",
        LOG,
        ctx["traefik_k8s_agent_collections"],
        workload.container_resources(
            cpu_limit=ctx["traefik_k8s_agent_cpu_limit"],
            mem_limit=ctx["traefik_k8s_agent_mem_limit"],
            cpu_request=ctx["traefik_k8s_agent_cpu_request"],
            mem_request=ctx["traefik_k8s_agent_mem_request"],
        ),
        parsers=ctx["traefik_k8s_agent_parsers"],
    )


def _access_log_rotate(ctx: Context) -> Manifest:
    return {
        "name": "access-log-rotate",
        "image": ctx["traefik_k8s_logrotate_image"],
        "imagePullPolicy": "IfNotPresent",
        # copytruncate, not SIGUSR1: signalling needs shareProcessNamespace, unset on this pod
        # on purpose. No readinessProbe: a sidecar's readiness would pull the whole edge out of
        # the Service.
        "command": ["/bin/sh", "-c", payload(ctx, "config/access-log-rotate.j2")],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [_mount("traefik-logs", LOG_DIRECTORY)],
        "resources": workload.container_resources(
            cpu_limit=ctx["traefik_k8s_logrotate_cpu_limit"],
            mem_limit=ctx["traefik_k8s_logrotate_mem_limit"],
            cpu_request=ctx["traefik_k8s_logrotate_cpu_request"],
            mem_request=ctx["traefik_k8s_logrotate_mem_request"],
        ),
    }


def _volumes(ctx: Context, acme: bool, crowdsec_on: bool, gate: bool) -> list[Manifest]:
    volumes: list[Manifest] = [
        {"name": "traefik-config", "configMap": {"name": "traefik-static"}}
    ]
    if gate:
        # LiveSync token gate: file-provider dynamic config.
        volumes.append(
            {
                "name": "traefik-livesync-gate",
                "secret": {"secretName": "traefik-livesync-gate"},
            }
        )
    if acme:
        volumes += [
            {
                "name": "traefik-cloudflare",
                "secret": {
                    "secretName": "traefik-cloudflare",
                    # 0440, not 0400: the container user reads secret files through the group
                    # bit.
                    "defaultMode": 0o440,
                },
            },
            {
                "name": "traefik-acme",
                "persistentVolumeClaim": {"claimName": "traefik-acme"},
            },
        ]
    volumes.append({"name": "traefik-tmp", "emptyDir": {}})
    if crowdsec_on:
        module = ctx["traefik_k8s_realip_plugin_module"]
        volumes += [
            *crowdsec.volumes("traefik"),
            # The traefik container gets only the key file; the sidecar's seed gets the whole
            # Secret.
            {
                "name": "crowdsec-key",
                "secret": {
                    "secretName": "traefik-crowdsec",
                    "defaultMode": 0o440,
                    "items": [{"key": "lapi_key", "path": "lapi_key"}],
                },
            },
            # ConfigMap key is `traefik-plugin.yml`; only the projected name carries the
            # leading dot.
            {
                "name": "cloudflare-realip-plugin",
                "configMap": {
                    "name": "traefik-cloudflare-realip",
                    "items": [
                        {
                            "key": "cloudflarerealip.go",
                            "path": f"src/{module}/cloudflarerealip.go",
                        },
                        {
                            "key": "traefik-plugin.yml",
                            "path": f"src/{module}/.traefik.yml",
                        },
                    ],
                },
            },
        ]
    volumes += [
        {"name": "traefik-plugins-storage", "emptyDir": {}},
        {
            "name": "traefik-logs",
            "emptyDir": {"sizeLimit": ctx["traefik_k8s_access_log_size"]},
        },
    ]
    return volumes


def deployment(ctx: Context) -> Manifest:
    uid = ctx["traefik_k8s_uid"]
    acme = ansible_bool(ctx["traefik_k8s_manage_acme"])
    crowdsec_on = ansible_bool(ctx["traefik_k8s_manage_crowdsec"])
    gate = ansible_bool(ctx["traefik_k8s_manage_livesync_gate"])
    # Gated so the key is absent, not empty, when neither ACME nor CrowdSec is on.
    init = []
    if acme:
        # kubelet's fsGroup makes acme.json 0660 at every mount; Traefik then drops the whole
        # resolver and nothing serves TLS while the deploy stays green. Runs every start: the
        # mount widens it.
        init.append(_fix_acme_permissions(ctx))
    if crowdsec_on:
        init += crowdsec.init_containers(ctx, LOG, uid, uid)
    containers = [_edge_container(ctx, acme, crowdsec_on, gate)]
    if crowdsec_on:
        # The bouncer fails open, so a dead agent costs detection, not serving.
        containers.append(_agent_sidecar(ctx))
    containers.append(_access_log_rotate(ctx))
    pod: Manifest = {
        # DECIDED: permanent posture (operator 2026-08-14) — with ETP Local
        # load-bearing for client IPs, announcement and placement stay on one node as a
        # unit; this pin only ever moves together with the L2Advertisement nodeSelector.
        # Pinned to the VIP-announcing node while the MetalLB L2Advertisement is pinned
        # to daniel-box: with externalTrafficPolicy Local, a VIP-backed pod on the other
        # node makes the announcer DROP all forwarded LAN traffic (the post-boot
        # DNS blackout).
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
        # DECIDED: no automountServiceAccountToken: false here; the kubernetesCRD provider needs the
        # token to reach the API server.
        # Edge/auth/DNS eviction ordering — see k8s/roles/cluster-base/builder.py.
        **workload.pod_shell(
            tier_priority_class(ctx["services"], "traefik"),
            service_account="traefik-ingress-controller",
            run_as_user=uid,
            run_as_group=uid,
            fs_group=uid,
        ),
    }
    if init:
        pod["initContainers"] = init
    pod["containers"] = containers
    pod["volumes"] = _volumes(ctx, acme, crowdsec_on, gate)
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "traefik", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate: two Traefiks racing on the RWO acme.json corrupt the account
            # registration.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "traefik"}},
            "template": {
                "metadata": {
                    "labels": {"app": "traefik", "netpol-baseline": "enforced"}
                },
                "spec": pod,
            },
        },
    }
