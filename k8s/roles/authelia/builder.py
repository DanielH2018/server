"""authelia's manifests: the portal, its redis session store and its CrowdSec agent.

Three levers choose the files. `authelia_k8s_redis_sessions` adds the four redis files,
`authelia_k8s_manage_oidc` the signing-key Secret and `authelia_k8s_manage_crowdsec` the
agent's Secret. A lever turned off stops rendering its files, and Flux deletes their live
objects. The redis claim is not one of the four files, so it stays.
"""

from lib.guard_jinja_env import ansible_bool
from renderer.builders import crowdsec, edge, workload
from renderer.builders.payload import opaque_secret, payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

from .builder_lib.claude_rules import claude_rules

# The sources a LAN rule admits.
RFC1918 = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
# The containerPort, the Service port and the NetworkPolicy port of the session store.
REDIS_PORT = 6379
# The redis image's own `redis` user and group, and the file its save rule writes.
REDIS_UID, REDIS_GID = 999, 1000
REDIS_DUMP = "dump.rdb"
LOG = crowdsec.AgentLog("authelia-logs", "/var/log/authelia", "authelia.log")
REDIS_AUTH = {
    "name": "REDISCLI_AUTH",
    "valueFrom": {"secretKeyRef": {"name": "authelia-redis", "key": "REDISCLI_AUTH"}},
}


# DECIDED: Flux deleting what a lever here drops is accepted (#13505, operator decision
# 2026-12-25). The redis claim stays, and turning the lever back on renders the objects again.
# authelia renders no `homelab/role` label (#3388, operator decision 2026-10-05), and the label
# does not guard against that delete.
PRUNE_LABEL = False


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    files = {
        "config-secret.yaml": [config_secret(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "forwardauth-middleware.yaml": forwardauth_middlewares(ctx),
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "service.yaml": [edge.default_service(ctx)],
    }
    if ansible_bool(ctx["authelia_k8s_redis_sessions"]):
        files |= {
            "deployment-redis.yaml": [redis_deployment(ctx)],
            # The fence ships with the role, not with netpol-baseline: the portal exits
            # without its session store, so a deploy of this role must carry the policy.
            "networkpolicy-redis.yaml": [redis_networkpolicy(ctx)],
            "redis-secret.yaml": [redis_secret(ctx)],
            "service-redis.yaml": [edge.service(ctx, "authelia-redis", REDIS_PORT)],
        }
    if ansible_bool(ctx["authelia_k8s_manage_oidc"]):
        # Its own Secret: the PEM is multi-line and Flux strips newlines from a substituted
        # value, so the role lists it in `render_sops_manifests`.
        files["oidc-jwk-secret.yaml"] = [
            opaque_secret(
                ctx,
                "authelia-oidc-jwk",
                {"key.pem": ctx["authelia_oidc_rsa_key_content"]},
            )
        ]
    if ansible_bool(ctx["authelia_k8s_manage_crowdsec"]):
        files["crowdsec-secret.yaml"] = [crowdsec_secret(ctx)]
    return files


def config_secret(ctx: Context) -> Manifest:
    data = {
        "configuration.yml": payload(
            {
                **ctx,
                "rfc1918_networks": RFC1918,
                "claude_rules": claude_rules(ctx, RFC1918),
            },
            "config/configuration.yml.j2",
        ),
        # Rendered on every deploy and mounted read-only, so a password change through the
        # portal does not persist.
        "users_database.yml": payload(ctx, "config/users_database.yml.j2"),
    }
    if ansible_bool(ctx["authelia_k8s_manage_claude_user"]):
        # Out of configuration.yml, which Authelia's template filter parses. The trailing
        # newline keeps the value a block scalar, which the standalone-value guard needs
        # while the value is empty, and `seed-claude-totp` strips it.
        data["claude-totp-secret"] = f"{ctx['authelia_claude_totp_secret']}\n"
    return opaque_secret(ctx, "authelia-config", data)


def deployment(ctx: Context) -> Manifest:
    uid, gid = ctx["puid"], ctx["pgid"]
    agent = ansible_bool(ctx["authelia_k8s_manage_crowdsec"])
    oidc = ansible_bool(ctx["authelia_k8s_manage_oidc"])
    env = [{"name": "TZ", "value": ctx["tz"]}]
    if oidc:
        # Runs Go templating over the config, so `jwks[].key` can read the signing key.
        env.append({"name": "X_AUTHELIA_CONFIG_FILTERS", "value": "template"})
    mounts = [
        # Outside /config, so the claim can own /config for the database.
        {"name": "authelia-secrets", "mountPath": "/secrets", "readOnly": True},
        *(
            [{"name": "authelia-oidc-jwk", "mountPath": "/oidc-jwk", "readOnly": True}]
            if oidc
            else []
        ),
        {"name": "authelia-config", "mountPath": "/config"},
        {"name": "authelia-tmp", "mountPath": "/tmp"},
        {"name": LOG.volume, "mountPath": LOG.directory},
    ]
    resources = workload.container_resources(
        cpu_limit=ctx["authelia_k8s_cpu_limit"],
        mem_limit=ctx["authelia_k8s_mem_limit"],
        cpu_request=ctx["authelia_k8s_cpu_request"],
        mem_request=ctx["authelia_k8s_mem_request"],
    )
    health = {"path": "/api/health", "port": "http"}
    portal = {
        "name": "authelia",
        "image": ctx["authelia_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "args": ["--config", "/secrets/configuration.yml"],
        "ports": [{"name": "http", "containerPort": ctx["container_item"]["port"]}],
        "env": env,
        # Read-only only while configuration.yml sets `server.disable_healthcheck`.
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": mounts,
        "readinessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": health,
            "initialDelaySeconds": 20,
            "periodSeconds": 30,
        },
        "resources": resources,
    }
    # The agent's seed first. It needs no network, so it overlaps the policy lag that
    # `wait-for-redis` waits out last.
    init = [crowdsec.config_install(ctx, LOG)] if agent else []
    if ansible_bool(ctx["authelia_k8s_manage_claude_user"]):
        init.append(seed_claude_totp(ctx, env, mounts, resources))
    if ansible_bool(ctx["authelia_k8s_redis_sessions"]):
        init.append(wait_for_redis(ctx))
    containers = [portal]
    if agent:
        containers.append(
            crowdsec.sidecar(
                ctx,
                "authelia",
                LOG,
                ctx["authelia_k8s_agent_collections"],
                workload.container_resources(
                    cpu_limit=ctx["authelia_k8s_agent_cpu_limit"],
                    mem_limit=ctx["authelia_k8s_agent_mem_limit"],
                    cpu_request=ctx["authelia_k8s_agent_cpu_request"],
                    mem_request=ctx["authelia_k8s_agent_mem_request"],
                ),
            )
        )
    # 0440, not 0400: secret files are owned root:fsGroup, and a non-root container reads
    # them through the group bit.
    volumes = [
        {
            "name": "authelia-secrets",
            "secret": {"secretName": "authelia-config", "defaultMode": 0o440},
        },
        *(
            [
                {
                    "name": "authelia-oidc-jwk",
                    "secret": {"secretName": "authelia-oidc-jwk", "defaultMode": 0o440},
                }
            ]
            if oidc
            else []
        ),
        {
            "name": "authelia-config",
            "persistentVolumeClaim": {"claimName": "authelia-config"},
        },
        {"name": "authelia-tmp", "emptyDir": {}},
        {"name": LOG.volume, "emptyDir": {"sizeLimit": ctx["authelia_k8s_log_size"]}},
        *(crowdsec.volumes("authelia") if agent else []),
    ]
    return _deployment(
        ctx,
        "authelia",
        {
            # Starting as the pod uid needs no SETUID or SETGID: the entrypoint su-execs
            # only when started as root. fsGroup makes the claim writable.
            **workload.pod_shell(
                tier_priority_class(ctx["services"], "authelia"),
                run_as_user=uid,
                run_as_group=gid,
                fs_group=gid,
            ),
            **({"initContainers": init} if init else {}),
            "containers": containers,
            "volumes": volumes,
        },
    )


def _deployment(ctx: Context, name: str, pod: Manifest) -> Manifest:
    """One of the role's two Deployments, each a single pod on the primary node.

    Both roll under Recreate, because each pod's claim is ReadWriteOnce.
    """
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": {"app": name, "netpol-baseline": "enforced"}},
                "spec": {
                    # Pinned to the node announcing the VIPs; the DECIDED marker in
                    # home-assistant's builder.py has why.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    **pod,
                },
            },
        },
    }


def seed_claude_totp(
    ctx: Context, env: list[Manifest], mounts: list[Manifest], resources: Manifest
) -> Manifest:
    """The init container that seeds claude-ui's TOTP row through Authelia's own CLI.

    The registration lives in the SQLite database on the claim, not in users_database.yml.
    `--force` rewrites the row from `authelia_claude_totp_secret` on every pod start, so a
    rotation lands when the changed Secret rolls the pod.

    Args:
        ctx: The role's render context.
        env: The portal's environment: the CLI loads the portal's configuration.yml.
        mounts: The portal's volume mounts.
        resources: The portal's resources.
    """
    # `migrate up` runs first because `totp generate` refuses a schema older than its binary,
    # which is the claim's state on the first start after a bump that adds a migration. The
    # CLI exits non-zero on "schema already up to date", so that text is matched.
    #
    # stdout goes to /dev/null: `totp generate` prints the otpauth:// URI, which carries the
    # shared secret, and pod logs ship to Loki. The secret arrives through the environment,
    # and `printf` strips the newline its block scalar adds. The three TOTP parameters are
    # stated because scripts/diagnostics/ui_login.py derives its codes from the same three.
    #
    # DECIDED: the seed fails open. A failure logs to stderr and exits 0, so the portal still
    # starts. Under Recreate a failing init container is an SSO outage for the fleet, which
    # is the trade `disable_startup_check: true` in configuration.yml.j2 refuses for SMTP
    # too, and the row this writes serves only claude-ui. A missing row shows as the UI
    # tier's two_factor login failing (`uv run pytest -m ui`), and this container's log
    # names the step that failed.
    script = (
        "if ! authelia storage migrate up --config /secrets/configuration.yml "
        ">/tmp/seed-claude-totp.log 2>&1 "
        "&& ! grep -q 'schema already up to date' /tmp/seed-claude-totp.log; then\n"
        "  cat /tmp/seed-claude-totp.log >&2;\n"
        '  echo "seed-claude-totp: storage migration failed, so the TOTP row was not seeded" >&2;\n'
        "  exit 0;\n"
        "fi; "
        "s=$(printf '%s' \"$CLAUDE_TOTP_SECRET\"); "
        f"if authelia storage user totp generate {ctx['authelia_k8s_claude_user']} "
        '--config /secrets/configuration.yml --secret "$s" --force '
        "--algorithm SHA1 --digits 6 --period 30 >/dev/null; then\n"
        '  echo "seed-claude-totp: seeded the TOTP row";\n'
        "else\n"
        '  echo "seed-claude-totp: totp generate failed, so the TOTP row was not seeded" >&2;\n'
        "fi"
    )
    return {
        "name": "seed-claude-totp",
        "image": ctx["authelia_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", script],
        "env": [
            *env,
            {
                "name": "CLAUDE_TOTP_SECRET",
                "valueFrom": {
                    "secretKeyRef": {
                        "name": "authelia-config",
                        "key": "claude-totp-secret",
                    }
                },
            },
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": mounts,
        "resources": resources,
    }


def wait_for_redis(ctx: Context) -> Manifest:
    """The init container that holds the portal until the session store answers.

    Authelia probes the session backend for about 9.5s at start and then exits. kube-router's
    source-pod lookup lags pod creation, so packets to a redis pod just recreated on a node
    are dropped for longer than that, and each exit takes SSO down under Recreate.
    """
    # `redis-cli`, not `nc -z`: the redis image has no busybox `nc`. PONG in the output is
    # the gate, because redis-cli exits 0 on a NOAUTH reply. Bounded at 60 x 2s, so a dead
    # redis fails the pod.
    script = (
        "i=0; "
        f"until redis-cli -h authelia-redis -p {REDIS_PORT} ping 2>/dev/null | grep -q PONG; do\n"
        "  i=$((i+1));\n"
        '  [ "$i" -ge 60 ] && echo "authelia-redis still unreachable after 120s" >&2 && exit 1;\n'
        "  sleep 2;\n"
        "done; "
        'echo "authelia-redis reachable after $((i*2))s"'
    )
    return {
        "name": "wait-for-redis",
        "image": ctx["authelia_k8s_redis_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", script],
        # redis-cli takes the password from the environment, so it never reaches argv.
        "env": [REDIS_AUTH],
        "securityContext": workload.hardened_security_context(non_root=True),
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="32Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }


def check_redis_dump(
    ctx: Context, mounts: list[Manifest], security: Manifest, resources: Manifest
) -> Manifest:
    """The init container that sets a damaged dump aside before redis loads it.

    Redis exits on a dump it cannot load, and the portal does not start without redis. An
    empty store only asks for a new sign-in, so a dump `redis-check-rdb` rejects is renamed.

    Args:
        ctx: The role's render context.
        mounts: The store's data mount.
        security: The redis container's security context.
        resources: The redis container's resources.
    """
    # An image without `redis-check-rdb` keeps the dump: a missing tool is no verdict on it.
    # Only the exit status is read, so the checker's output is discarded.
    script = (
        "cd /data || exit 0\n"
        f"if [ -f {REDIS_DUMP} ] && command -v redis-check-rdb >/dev/null "
        f"&& ! redis-check-rdb {REDIS_DUMP} >/dev/null 2>&1; then\n"
        f"  mv -f {REDIS_DUMP} {REDIS_DUMP}.damaged\n"
        '  echo "check-dump: set a damaged dump aside, so redis starts empty" >&2\n'
        "fi\n"
        "exit 0"
    )
    return {
        "name": "check-dump",
        "image": ctx["authelia_k8s_redis_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["/bin/sh", "-c", script],
        "securityContext": security,
        "volumeMounts": mounts,
        "resources": resources,
    }


def redis_deployment(ctx: Context) -> Manifest:
    """The session store, which only the portal dials.

    DECIDED: the pod names none of the portal's ConfigMaps or Secrets, because each one it
    named would roll the session store, and stop sign-in until the new pod is up, on a portal
    config change.
    """
    probe = {"exec": {"command": ["redis-cli", "ping"]}}
    security = workload.hardened_security_context(
        non_root=True, run_as_user=REDIS_UID, run_as_group=REDIS_GID
    )
    data = [{"name": "redis-data", "mountPath": "/data"}]
    resources = workload.container_resources(
        cpu_limit=ctx["authelia_k8s_redis_cpu_limit"],
        mem_limit=ctx["authelia_k8s_redis_mem_limit"],
        cpu_request=ctx["authelia_k8s_redis_cpu_request"],
        mem_request=ctx["authelia_k8s_redis_mem_request"],
    )
    redis = {
        "name": "redis",
        "image": ctx["authelia_k8s_redis_image"],
        "imagePullPolicy": "IfNotPresent",
        # The password reaches redis through the config file, never argv, where `ps` and
        # `kubectl describe` show it.
        "command": ["redis-server", "/etc/redis/redis.conf"],
        "ports": [{"containerPort": REDIS_PORT}],
        "securityContext": security,
        "env": [REDIS_AUTH],
        "volumeMounts": [
            {"name": "redis-config", "mountPath": "/etc/redis", "readOnly": True},
            *data,
        ],
        "readinessProbe": {**probe, "initialDelaySeconds": 2, "periodSeconds": 10},
        "livenessProbe": {**probe, "initialDelaySeconds": 15, "periodSeconds": 30},
        "resources": resources,
    }
    return _deployment(
        ctx,
        "authelia-redis",
        {
            # fsGroup makes the claim writable by the redis group.
            **workload.pod_shell(
                tier_priority_class(ctx["services"], "authelia"), fs_group=REDIS_GID
            ),
            "initContainers": [check_redis_dump(ctx, data, security, resources)],
            "containers": [redis],
            "volumes": [
                {
                    "name": "redis-config",
                    "secret": {
                        "secretName": "authelia-redis",
                        "items": [{"key": "redis.conf", "path": "redis.conf"}],
                    },
                },
                # A claim in no backup: sessions outlive a restart, and losing the volume
                # costs one new sign-in.
                {
                    "name": "redis-data",
                    "persistentVolumeClaim": {"claimName": "authelia-redis-data"},
                },
            ],
        },
    )


def redis_secret(ctx: Context) -> Manifest:
    """The session store's password and config, the one Secret its pod reads.

    A change here moves `checksum/restart` on authelia-redis, which rolls redis. Sign-in is
    unavailable until the new pod is up, and the stored sessions survive.
    """
    password = ctx["authelia_redis_password"]
    conf = (
        f"requirepass {password}\n"
        "# A snapshot each minute that had a write, and a last one on SIGTERM.\n"
        "dir /data\n"
        f"dbfilename {REDIS_DUMP}\n"
        "save 60 1\n"
        "appendonly no\n"
        "# A full or read-only volume must never refuse a sign-in or hold up a restart.\n"
        "stop-writes-on-bgsave-error no\n"
        "shutdown-on-sigterm force\n"
        "# Below the container limit so redis evicts the oldest sessions rather than being OOM-killed.\n"
        f"maxmemory {ctx['authelia_k8s_redis_maxmemory']}\n"
        "maxmemory-policy allkeys-lru\n"
    )
    return opaque_secret(
        ctx, "authelia-redis", {"REDISCLI_AUTH": password, "redis.conf": conf}
    )


def redis_networkpolicy(ctx: Context) -> Manifest:
    """The session store's caller fence, from the `netpol_fences` item on the role's entry.

    The item's `role_owned: true` keeps netpol-baseline from rendering a second copy. The
    crowdsec agent shares the portal's pod, so it arrives as `app: authelia` too.

    Raises:
        StopIteration: The entry holds no item for `authelia-redis`, which fails the render
            where a default would ship no policy.
    """
    fence = next(
        item
        for item in ctx["container_item"]["netpol_fences"]
        if item["app"] == "authelia-redis"
    )
    return edge.networkpolicy(ctx, fence["app"], fence["port"], fence["from"])


def crowdsec_secret(ctx: Context) -> Manifest:
    """What the agent's config seed installs, and the agent's LAPI password."""
    whitelist = role_file(ctx, "files/crowdsec-whitelist.yaml", role="crowdsec")
    remote = role_file(
        ctx, "files/crowdsec-trusted-remote-whitelist.yaml", role="crowdsec"
    )
    apps = role_file(
        ctx, "files/crowdsec-authenticated-app-whitelist.yaml", role="crowdsec"
    )
    return opaque_secret(
        ctx,
        "authelia-crowdsec",
        {
            "AGENT_PASSWORD": ctx["crowdsec_k8s_agent_password"],
            "acquis.yaml": (
                "filenames:\n"
                f"  - {LOG.directory}/{LOG.file}\n"
                "labels:\n"
                "  type: authelia\n"
            ),
            "whitelist.yaml": f"{whitelist}\n",
            "trusted-remote-whitelist.yaml": f"{remote}\n",
            "authenticated-app-whitelist.yaml": f"{apps}\n",
        },
    )


def forwardauth_middlewares(ctx: Context) -> list[Manifest]:
    """The `authelia` chain every protected route names, after its two members.

    The observability role copies the same three into its namespace, and
    tests/k8s/edge/test_forwardauth_rebuilds_request_target.py holds the copies equal. The
    members come first because an apply walks the file top to bottom.
    """
    namespace = ctx["k8s_namespace"]
    port = ctx["container_item"]["port"]

    def middleware(name: str, spec: Manifest) -> Manifest:
        return {
            "apiVersion": "traefik.io/v1alpha1",
            "kind": "Middleware",
            "metadata": {"name": name, "namespace": namespace},
            "spec": spec,
        }

    # DECIDED: forwardAuth keeps `trustForwardHeader: true`, and the request-target headers are
    # cleared ahead of it instead. Traefik fills X-Forwarded-Host/-Uri/-Method on the auth request
    # only when the incoming request lacks them, and Authelia authorizes the object those three
    # headers name. An empty value in `customRequestHeaders` deletes the header (Traefik
    # pkg/middlewares/headers), so forwardAuth always rebuilds them from the request itself.
    # X-Forwarded-For and X-Forwarded-Proto are deliberately NOT cleared:
    #   - X-Forwarded-For carries the client address past Cloudflare, which Authelia's
    #     regulation and network rules key on. An empty value would also leave the key present
    #     and break forwardAuth's append to it.
    #   - X-Forwarded-Proto is set by `default-headers` on the https entrypoint before any router
    #     middleware runs; clearing it here would make Authelia see `http`.
    # Turning trustForwardHeader off instead would collapse every public client to its Cloudflare
    # edge address for Authelia. The backend also stops receiving X-Forwarded-Host; apps fall
    # back to the Host header, which carries the same value.
    return [
        middleware(
            "authelia-strip-forwarded-target",
            {
                "headers": {
                    "customRequestHeaders": {
                        "X-Forwarded-Host": "",
                        "X-Forwarded-Uri": "",
                        "X-Forwarded-Method": "",
                    }
                }
            },
        ),
        # Only the `authelia` chain may name this one, never a route.
        middleware(
            "authelia-forwardauth",
            {
                "forwardAuth": {
                    "address": f"http://authelia.{namespace}.svc.cluster.local:{port}/api/authz/forward-auth",
                    "trustForwardHeader": True,
                    "authResponseHeaders": [
                        "Remote-User",
                        "Remote-Groups",
                        "Remote-Name",
                        "Remote-Email",
                    ],
                    "maxResponseBodySize": 1048576,
                }
            },
        ),
        # Every protected IngressRoute, the dashboard route and the livesync routers name it.
        middleware(
            "authelia",
            {
                "chain": {
                    "middlewares": [
                        {"name": "authelia-strip-forwarded-target"},
                        {"name": "authelia-forwardauth"},
                    ]
                }
            },
        ),
    ]
