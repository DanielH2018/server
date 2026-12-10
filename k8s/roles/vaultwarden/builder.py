"""vaultwarden's manifests: the vault, its Secret, and the routes behind the source allowlist."""

from renderer.builders import edge, workload
from renderer.builders.role import Context, Manifest

ALLOWLIST = "vaultwarden-lan-only"
SECRET = "vaultwarden-secrets"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "deployment.yaml": [deployment(ctx)],
        # The allowlist is the vault API's only gate.
        "ingressroute.yaml": [
            *edge.default_ingressroutes(ctx, extra_middlewares=[ALLOWLIST]),
            probe_route(ctx),
        ],
        "middleware.yaml": [allowlist(ctx)],
        "secret.yaml": [secret(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def probe_route(ctx: Context) -> Manifest:
    """The route that admits pods to exactly `/`, the static web-vault page.

    The blackbox ingress probe is a pod, outside the allowlist, and probes the bare host.
    `edge.monitoring_route` cannot write this route, because it matches a PathPrefix, and
    `/` as a prefix is the whole API.
    """
    entry = ctx["container_item"]
    host = f"{entry['hostname']}.local.{ctx['domain']}"
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {"name": "vaultwarden-probe", "namespace": ctx["k8s_namespace"]},
        "spec": {
            "entryPoints": ["https"],
            "routes": [
                {
                    "kind": "Rule",
                    "match": (
                        f"Host(`{host}`) && Path(`/`) "
                        f"&& ClientIP(`{ctx['k3s_pod_cidr']}`)"
                    ),
                    "priority": 100,
                    "middlewares": [{"name": "rate-limit"}],
                    "services": [{"name": entry["name"], "port": entry["port"]}],
                }
            ],
            "tls": edge.route_tls(ctx, "modern"),
        },
    }


def allowlist(ctx: Context) -> Manifest:
    """The source allowlist that gates the vault API.

    The API carries no Authelia, because the Bitwarden clients cannot follow its 302. A
    hostname is not access control.
    """
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        "metadata": {"name": ALLOWLIST, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "ipAllowList": {"sourceRange": list(ctx["vaultwarden_k8s_allowed_sources"])}
        },
    }


def secret(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": SECRET, "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": {
            "SMTP_USERNAME": ctx["email"],
            "SMTP_FROM": ctx["email"],
            "SMTP_PASSWORD": ctx["smtp_notify_app_password"],
            "PUSH_INSTALLATION_ID": ctx["vaultwarden_push_installation_id"],
            "PUSH_INSTALLATION_KEY": ctx["vaultwarden_push_installation_key"],
        },
    }


def deployment(ctx: Context) -> Manifest:
    entry = ctx["container_item"]
    port, domain = entry["port"], ctx["domain"]
    uid = ctx["vaultwarden_k8s_uid"]
    alive = {"path": "/alive", "port": port}
    env = {
        # The image binds port 80 by default, which a non-root uid cannot.
        "ROCKET_PORT": str(port),
        # WebAuthn and attachment links are built from this, so it must match the route.
        "DOMAIN": f"https://{entry['hostname']}.local.{domain}",
        # Vaultwarden reads an unparsable value as unset, and unset is true. Anything but
        # the bool `true` therefore renders `false`.
        "SIGNUPS_ALLOWED": (
            "true" if ctx["vaultwarden_k8s_signups_allowed"] is True else "false"
        ),
        "INVITATIONS_ALLOWED": "false",
        "ORG_CREATION_USERS": "none",
        "PASSWORD_HINTS_ALLOWED": "false",
        "SHOW_PASSWORD_HINT": "false",
        "EMERGENCY_ACCESS_ALLOWED": "false",
        "SENDS_ALLOWED": "false",
        "IP_HEADER_TRUSTED_PROXIES": ctx["vaultwarden_k8s_trusted_proxies"],
        # Outside /data, so the cache (one file per vault domain) never reaches a backup.
        "ICON_CACHE_FOLDER": "/tmp/icon_cache",
        "HTTP_REQUEST_BLOCK_REGEX": f"(^|[.]){domain.replace('.', '[.]')}$",
        # Keeps each icon request's domain out of Loki; failed logins still log.
        "LOG_LEVEL": "info,vaultwarden::api::icons=warn",
        "EXTENDED_LOGGING": "true",
        # No ADMIN_TOKEN is set, which disables /admin entirely.
        "SMTP_HOST": "smtp.gmail.com",
        "SMTP_PORT": "465",
        "SMTP_SECURITY": "force_tls",
        "SMTP_FROM_NAME": "Vaultwarden",
        # Relays through Bitwarden's US push servers; the installation ID and key come from
        # bitwarden.com/host.
        "PUSH_ENABLED": "true",
    }
    container = {
        "name": "vaultwarden",
        "image": ctx["vaultwarden_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "env": [{"name": name, "value": value} for name, value in env.items()],
        "envFrom": [{"secretRef": {"name": SECRET}}],
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "readinessProbe": {
            "httpGet": alive,
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "httpGet": alive,
            "initialDelaySeconds": 15,
            "periodSeconds": 30,
        },
        "volumeMounts": [
            {"name": "vaultwarden-data", "mountPath": "/data"},
            {"name": "vaultwarden-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["vaultwarden_k8s_cpu_limit"],
            mem_limit=ctx["vaultwarden_k8s_mem_limit"],
            cpu_request=ctx["vaultwarden_k8s_cpu_request"],
            mem_request=ctx["vaultwarden_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "vaultwarden", "namespace": ctx["k8s_namespace"]},
        "spec": {
            **workload.spec_shell("Recreate"),
            "replicas": ctx["vaultwarden_k8s_replicas"],
            "selector": {"matchLabels": {"app": "vaultwarden"}},
            "template": {
                "metadata": {
                    "labels": {"app": "vaultwarden", "netpol-baseline": "enforced"}
                },
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "containers": [container],
                    "volumes": [
                        {
                            "name": "vaultwarden-data",
                            "persistentVolumeClaim": {
                                "claimName": ctx["vaultwarden_k8s_claim"]
                            },
                        },
                        {"name": "vaultwarden-tmp", "emptyDir": {"sizeLimit": "256Mi"}},
                    ],
                },
            },
        },
    }
