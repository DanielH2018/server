"""traefik's Deployment: the edge container, its CrowdSec agent and the access-log rotator."""

from lib.guard_jinja_env import ansible_bool
from renderer.builders import crowdsec, workload
from renderer.builders.payload import flat_key, payload
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

from .configs import LOG_DIRECTORY, LOG_FILE, bouncer_files
from .middlewares import bouncer_checksum

LOG = crowdsec.AgentLog("traefik-logs", LOG_DIRECTORY, LOG_FILE)
# Fixed in the Kubernetes client: the kubernetesCRD provider's in-cluster client reads no other.
TOKEN_DIRECTORY = "/var/run/secrets/kubernetes.io/serviceaccount"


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

    `/ping` answers 200 from the moment the process is up. If a plugin does not load, the
    `crowdsec` Middleware the https entrypoint names resolves to "invalid middleware type",
    every router on that entrypoint is rejected, and the pod sits Ready serving 404. Traefik
    loads its plugins once, at process start.

    The target is the `traefik-edge-selfcheck` route: a router on the https entrypoint backed
    by `ping@internal`, so it carries the crowdsec middleware chain but depends on no other
    workload. Plugin missing: the router is rejected with all the others, the probe reads 404,
    and kubelet restarts the container. Every plugin ships from a ConfigMap, so a restart
    does not repair a broken one: the pod shows CrashLoopBackOff rather than green.

    A startupProbe rather than a liveness one: it is scoped to boot, when the plugins load, so
    a steady-state wobble in CrowdSec can never restart-loop the edge. It also
    suppresses the readiness probe until it passes, which keeps a routerless Traefik out of
    the Service.
    """
    return {
        "httpGet": {
            "path": "/.well-known/traefik-edge-selfcheck",
            "port": "https",
            "scheme": "HTTPS",
        },
        # 3 minutes of tolerance (36 x 5s). The bouncer's updateMaxFailure gives an hour before a
        # dead LAPI turns into a blanket 403, so this window closes well inside the one case where
        # a healthy edge could still fail the probe.
        "periodSeconds": 5,
        "failureThreshold": 36,
        # 3s, not 1s: each attempt is a full TLS handshake plus the middleware chain, and 1s can
        # expire on a healthy cold-booting Traefik, burning all attempts.
        "timeoutSeconds": 3,
    }


def _edge_container(
    ctx: Context, acme: bool, crowdsec_on: bool, gate: bool
) -> Manifest:
    mounts = [
        _mount("traefik-config", "/config", True),
        _mount("traefik-api-token", TOKEN_DIRECTORY, True),
        # Traefik resolves ./plugins-local/src/<moduleName>/ against its working directory, /.
        _mount("traefik-plugins", "/plugins-local", True),
    ]
    if gate:
        mounts.append(_mount("traefik-livesync-gate", "/etc/traefik-file", True))
    # Not /run/secrets: it holds the ServiceAccount token, and a Secret mount over it stops
    # runc.
    if acme:
        mounts.append(_mount("traefik-cloudflare", "/secrets", True))
    if crowdsec_on:
        mounts.append(_mount("crowdsec-key", "/secrets/crowdsec", True))
    if acme:
        mounts.append(_mount("traefik-acme", "/data"))
    mounts += [
        # Shared with the crowdsec-agent sidecar, which tails access.log.
        _mount("traefik-logs", LOG_DIRECTORY),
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
        "image": ctx["k8s_alpine_image"],
        "imagePullPolicy": "IfNotPresent",
        # copytruncate, not SIGUSR1: signalling needs shareProcessNamespace, unset on this pod
        # on purpose. No readinessProbe, and a script that outlives a failed rotation: a sidecar
        # that is not Ready, or not running, pulls the whole edge out of the Service.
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


def _plugin_source(configmap: str, module: str, paths: dict[str, str]) -> Manifest:
    """The projection of a plugin's ConfigMap into `module`'s directory, by key and path."""
    return {
        "configMap": {
            "name": configmap,
            "items": [
                {"key": key, "path": f"src/{module}/{path}"}
                for key, path in paths.items()
            ],
        }
    }


def _plugins_volume(ctx: Context, crowdsec_on: bool) -> Manifest:
    """Every plugin's source, in one volume.

    One, because a second mount below a read-only one has no mount point.
    """
    # ConfigMap key is `traefik-plugin.yml`; only the projected name carries the leading dot.
    manifest = {"traefik-plugin.yml": ".traefik.yml"}
    sources = [
        _plugin_source(
            "traefik-sessionstrip",
            "homelab/sessionstrip",
            {"sessionstrip.go": "sessionstrip.go", **manifest},
        )
    ]
    if crowdsec_on:
        sources += [
            _plugin_source(
                "traefik-cloudflare-realip",
                ctx["traefik_k8s_realip_plugin_module"],
                {"cloudflarerealip.go": "cloudflarerealip.go", **manifest},
            ),
            _plugin_source(
                "traefik-crowdsec-bouncer",
                ctx["traefik_k8s_bouncer_plugin_module"],
                {flat_key(path): path for path in bouncer_files(ctx)},
            ),
        ]
    return {"name": "traefik-plugins", "projected": {"sources": sources}}


def _api_token_volume() -> Manifest:
    """The three files an automounted token volume holds, for the one container that mounts it."""
    namespace = {"path": "namespace", "fieldRef": {"fieldPath": "metadata.namespace"}}
    return {
        "name": "traefik-api-token",
        "projected": {
            "sources": [
                {"serviceAccountToken": {"path": "token", "expirationSeconds": 3607}},
                {
                    "configMap": {
                        "name": "kube-root-ca.crt",
                        "items": [{"key": "ca.crt", "path": "ca.crt"}],
                    }
                },
                {"downwardAPI": {"items": [namespace]}},
            ]
        },
    }


def _volumes(ctx: Context, acme: bool, crowdsec_on: bool, gate: bool) -> list[Manifest]:
    volumes: list[Manifest] = [
        {"name": "traefik-config", "configMap": {"name": "traefik-static"}},
        _api_token_volume(),
        _plugins_volume(ctx, crowdsec_on),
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
        ]
    volumes.append(
        {
            "name": "traefik-logs",
            "emptyDir": {"sizeLimit": ctx["traefik_k8s_access_log_size"]},
        }
    )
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
        init.append(crowdsec.config_install(ctx, LOG))
    containers = [_edge_container(ctx, acme, crowdsec_on, gate)]
    if crowdsec_on:
        # Traefik leaves its Service while any container here is down, so the agent restarts
        # inside its own.
        containers.append(_agent_sidecar(ctx))
    containers.append(_access_log_rotate(ctx))
    pod: Manifest = {
        # DECIDED: permanent posture (operator 2026-08-14) — with ETP Local
        # load-bearing for client IPs, announcement and placement stay on one node as a
        # unit; this pin only ever moves together with the L2Advertisement nodeSelector.
        "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
        # DECIDED: the token is not automounted. `traefik-api-token` projects it into the traefik
        # container alone, whose kubernetesCRD provider needs it to reach the API server.
        # Edge/auth/DNS eviction ordering — see k8s/roles/cluster-base/builder.py.
        **workload.pod_shell(
            tier_priority_class(ctx["services"], "traefik"),
            service_account="traefik-ingress-controller",
            automount=False,
            run_as_user=uid,
            run_as_group=uid,
            fs_group=uid,
        ),
    }
    if init:
        pod["initContainers"] = init
    pod["containers"] = containers
    pod["volumes"] = _volumes(ctx, acme, crowdsec_on, gate)
    template_metadata: Manifest = {
        "labels": {"app": "traefik", "netpol-baseline": "enforced"}
    }
    if crowdsec_on:
        template_metadata["annotations"] = {"checksum/bouncer": bouncer_checksum(ctx)}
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
                "metadata": template_metadata,
                "spec": pod,
            },
        },
    }
