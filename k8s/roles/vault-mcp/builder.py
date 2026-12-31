"""vault-mcp's manifests: the livesync-cli mirror and the MCP server beside it, in one pod."""

import json

from lib.repo_paths import K8S_ROLES
from renderer.builders import edge, workload
from renderer.builders.payload import role_scripts
from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import entry_port

NAME = "vault-mcp"
ALLOWLIST = "vault-mcp-anthropic-only"
PASSPHRASE = "vault-mcp-passphrase"
SCRIPT = "vault-mcp-script"
# A `livesync_db_password` rotation rolls this pod.
OUTSIDE_SECRETS = {"livesync": ["livesync_db_password"]}
# JSON.stringify escapes the two secrets. Substituting them into the ConfigMap's JSON would
# not: Flux pastes a value's raw text, so a `"` in the passphrase breaks the file.
WRITE_SETTINGS = " ".join(
    [
        'const fs = require("fs");',
        'const s = JSON.parse(fs.readFileSync("/config/settings.json", "utf8"));',
        "s.couchDB_PASSWORD = process.env.COUCHDB_PASSWORD;",
        "s.passphrase = process.env.LIVESYNC_PASSPHRASE;",
        'fs.writeFileSync("/settings/settings.json", JSON.stringify(s), {mode: 0o600});',
    ]
)


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "anthropic-allowlist.yaml": [anthropic_allowlist(ctx)],
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, public_middlewares=[ALLOWLIST]
        ),
        "networkpolicy.yaml": [outbound(ctx)],
        "passphrase-secret.yaml": [passphrase_secret(ctx)],
        "script-configmap.yaml": [script_configmap(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def anthropic_allowlist(ctx: Context) -> Manifest:
    """The Middleware that admits only Anthropic's egress to the public route.

    `depth: 1` reads the client `cloudflare-realip` wrote into X-Forwarded-For. Without it
    Traefik matches the TCP peer, a Cloudflare edge, and refuses every call. Origin-pull mTLS
    on a public host proves that a request came through Cloudflare. The `.local.` route
    carries no list: blackbox-extra calls it from the pod CIDR.
    """
    # DECIDED: the public route admits only Anthropic's egress (ADR-0050).
    return {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "Middleware",
        "metadata": {"name": ALLOWLIST, "namespace": ctx["k8s_namespace"]},
        "spec": {
            "ipAllowList": {
                "sourceRange": list(ctx["vault_mcp_connector_sources"]),
                "ipStrategy": {"depth": 1},
            }
        },
    }


def outbound(ctx: Context) -> Manifest:
    """livesync-cli syncs with CouchDB, and the server reads Authelia's keys by LAN name."""
    livesync = edge.app_rule("livesync", entry_port(ctx["services"], "livesync"))
    return edge.egress(ctx, NAME, [livesync, edge.lan_route_rule()], internet=False)


def configmap(ctx: Context) -> Manifest:
    settings = json.dumps(ctx["vault_mcp_livesync_settings"])
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "vault-mcp-config", "namespace": ctx["k8s_namespace"]},
        "data": {"settings.json": f"{settings}\n"},
    }


def script_configmap(ctx: Context) -> Manifest:
    """The server and each module it imports, which the pod mounts at /app."""
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": SCRIPT, "namespace": ctx["k8s_namespace"]},
        # homelab-mcp's transport allowlist and MCP server class ship too, so an edit there rolls
        # this pod.
        "data": role_scripts(
            ctx,
            "files/vault_server.py",
            roots=(K8S_ROLES / "homelab-mcp" / "files",),
            image_packages=(
                "cryptography",
                "jwt",
                "mcp",
                "starlette",
                "uvicorn",
                "yaml",
            ),
        ),
    }


def passphrase_secret(ctx: Context) -> Manifest:
    """The vault's end-to-end passphrase, which ships whole (`render_sops_manifests`).

    It is a Secret of its own because Flux would type a substituted passphrase such as
    `yes` or `0123` as a non-string.
    """
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": PASSPHRASE, "namespace": ctx["k8s_namespace"]},
        "type": "Opaque",
        "stringData": {"LIVESYNC_PASSPHRASE": ctx["livesync_e2ee_passphrase"]},
    }


def _secret_env(name: str, secret: str) -> Manifest:
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": secret, "key": name}}}


def deployment(ctx: Context) -> Manifest:
    domain = ctx["domain"]
    port = ctx["container_item"]["port"]
    uid = ctx["vault_mcp_k8s_uid"]
    cli_image = ctx["vault_mcp_k8s_livesync_cli_image"]
    settings_mount = {"name": "vault-mcp-settings", "mountPath": "/settings"}
    vault_mount = {"name": "vault-mcp-vault", "mountPath": "/vault"}
    write_settings = {
        "name": "write-settings",
        "image": cli_image,
        "imagePullPolicy": "IfNotPresent",
        "command": ["node", "-e", WRITE_SETTINGS],
        "env": [
            # DECIDED: the bridge logs in as CouchDB's admin, from livesync's own Secret, so a
            # rotation reaches the bridge with no step of its own.
            _secret_env("COUCHDB_PASSWORD", "livesync"),
            _secret_env("LIVESYNC_PASSPHRASE", PASSPHRASE),
        ],
        "volumeMounts": [
            {"name": "vault-mcp-config", "mountPath": "/config"},
            settings_mount,
        ],
        "securityContext": workload.hardened_security_context(non_root=True),
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="32Mi"
        ),
    }
    # DECIDED: no `workload.restart_in_place`, so a daemon that keeps exiting takes the MCP
    # server out of its Service. The server would otherwise answer from a part-empty /vault and
    # accept writes that reach no device.
    livesync_cli = {
        "name": "livesync-cli",
        "image": cli_image,
        "imagePullPolicy": "IfNotPresent",
        "args": [
            "--settings",
            "/settings/settings.json",
            "--vault",
            "/vault",
            "daemon",
        ],
        "env": [{"name": "LIVESYNC_DB_PATH", "value": "/data"}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "volumeMounts": [
            {"name": "vault-mcp-db", "mountPath": "/data"},
            vault_mount,
            settings_mount,
            {"name": "vault-mcp-tmp", "mountPath": "/tmp"},
        ],
        "resources": workload.container_resources(
            cpu_limit=ctx["vault_mcp_k8s_cpu_limit"],
            mem_limit=ctx["vault_mcp_k8s_mem_limit"],
            cpu_request=ctx["vault_mcp_k8s_cpu_request"],
            mem_request=ctx["vault_mcp_k8s_mem_request"],
        ),
    }
    env = {
        "VAULT_MCP_RESOURCE_URL": ctx["vault_mcp_connector_url"],
        "VAULT_MCP_ISSUER": ctx["authelia_public_url"],
        # The LAN name: the pod reaches Authelia through Traefik, as Grafana does.
        "VAULT_MCP_JWKS_URL": f"https://auth.local.{domain}/jwks.json",
        "VAULT_MCP_OPERATOR_SUB": ctx["vault_mcp_operator_sub"],
        "VAULT_MCP_ROOT": "/vault",
        "VAULT_MCP_EXCLUDE_PATHS": "\n".join(ctx["vault_mcp_exclude_paths"]),
        # Trusted hosts for the MCP transport's DNS-rebinding guard (else 421).
        "MCP_HOSTS": f"vault-mcp.{domain} vault-mcp.local.{domain}",
        "PORT": str(port),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    server = {
        "name": NAME,
        "image": workload.built_image(ctx, "vault-mcp"),
        "imagePullPolicy": "IfNotPresent",
        "command": ["python", "/app/vault_server.py"],
        "ports": [{"containerPort": port}],
        "securityContext": workload.hardened_security_context(non_root=True),
        "env": [{"name": name, "value": value} for name, value in env.items()],
        "volumeMounts": [
            {"name": SCRIPT, "mountPath": "/app", "readOnly": True},
            vault_mount,
            {"name": "vault-mcp-server-tmp", "mountPath": "/tmp"},
        ],
        "readinessProbe": {
            "httpGet": {"path": "/health", "port": port},
            "initialDelaySeconds": 5,
            "periodSeconds": 10,
        },
        "livenessProbe": {
            "tcpSocket": {"port": port},
            "initialDelaySeconds": 20,
            "periodSeconds": 30,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["vault_mcp_k8s_server_cpu_limit"],
            mem_limit=ctx["vault_mcp_k8s_server_mem_limit"],
            cpu_request=ctx["vault_mcp_k8s_server_cpu_request"],
            mem_request=ctx["vault_mcp_k8s_server_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": NAME, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # An RWO claim, and livesync-cli allows one process per database directory.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {"labels": {"app": NAME, "netpol-baseline": "enforced"}},
                "spec": {
                    **workload.pod_shell(
                        "homelab-best-effort",
                        run_as_user=uid,
                        run_as_group=uid,
                        fs_group=uid,
                    ),
                    "initContainers": [write_settings],
                    "containers": [livesync_cli, server],
                    "volumes": [
                        {
                            "name": "vault-mcp-db",
                            "persistentVolumeClaim": {"claimName": "vault-mcp-db"},
                        },
                        {
                            "name": "vault-mcp-vault",
                            "persistentVolumeClaim": {"claimName": "vault-mcp-vault"},
                        },
                        {
                            "name": "vault-mcp-config",
                            "configMap": {"name": "vault-mcp-config"},
                        },
                        {
                            "name": "vault-mcp-settings",
                            "emptyDir": {"medium": "Memory"},
                        },
                        {"name": "vault-mcp-tmp", "emptyDir": {}},
                        {"name": "vault-mcp-server-tmp", "emptyDir": {}},
                        {"name": SCRIPT, "configMap": {"name": SCRIPT}},
                    ],
                },
            },
        },
    }
