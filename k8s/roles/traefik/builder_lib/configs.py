"""traefik's ConfigMaps and Secrets: static config, plugin source, tokens and the LiveSync gate."""

from pathlib import Path

from renderer.builders.payload import (
    flat_key,
    opaque_secret,
    payload,
    role_file,
    role_file_base64,
)
from renderer.builders.role import Context, Manifest

from .middlewares import ORIGIN_PULL_CA

BOUNCER_SOURCE = "files/plugins/crowdsec-bouncer"

# The log the crowdsec-agent sidecar tails, shared through the `traefik-logs` volume.
LOG_DIRECTORY = "/var/log/traefik"
LOG_FILE = "access.log"


def static_config(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "traefik-static", "namespace": ctx["k8s_namespace"]},
        "data": {"traefik.yml": payload(ctx, "config/traefik.yml.j2")},
    }


def repo_plugin(ctx: Context, directory: str, source: str) -> Manifest:
    """The ConfigMap of a plugin written in this repo: its one Go file and its manifest.

    Args:
        ctx: The role's render context.
        directory: The plugin's directory under `files/`, which also names the ConfigMap.
        source: The Go file's name.
    """
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": f"traefik-{directory}",
            "namespace": ctx["k8s_namespace"],
        },
        "data": {
            name: role_file(ctx, f"files/{directory}/{name}") + "\n"
            for name in (source, "traefik-plugin.yml")
        },
    }


def bouncer_files(ctx: Context) -> list[str]:
    """The path of each file of the bouncer plugin's source, relative to its module root."""
    root = Path(ctx["role_path"]) / BOUNCER_SOURCE
    return sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )


def bouncer_plugin(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "traefik-crowdsec-bouncer",
            "namespace": ctx["k8s_namespace"],
        },
        # Not `data`: Flux substitutes into this tag, so a `${` in upstream's Go would change.
        "binaryData": {
            flat_key(path): role_file_base64(ctx, f"{BOUNCER_SOURCE}/{path}")
            for path in bouncer_files(ctx)
        },
    }


def cloudflare_token(ctx: Context) -> Manifest:
    # As CF_DNS_API_TOKEN_FILE: keeps the token out of the pod spec; lego strips a trailing
    # newline.
    return opaque_secret(
        ctx, "traefik-cloudflare", {"cf_dns_token": ctx["cloudflare_dns_token"]}
    )


def crowdsec_secret(ctx: Context) -> Manifest:
    """The Secret of two consumers: the traefik container's key file and the sidecar's seed.

    The traefik container mounts `lapi_key`, which stays out of the Middleware CRD because the
    read-only kubeconfig can read CRDs. The sidecar reads `acquis.yaml` and the whitelist.
    """
    return opaque_secret(
        ctx,
        "traefik-crowdsec",
        {
            "lapi_key": ctx["crowdsec_k8s_bouncer_api_key"],
            "AGENT_PASSWORD": ctx["crowdsec_k8s_agent_password"],
            "acquis.yaml": (
                f"filenames:\n  - {LOG_DIRECTORY}/{LOG_FILE}\nlabels:\n  type: traefik\n"
            ),
            "authenticated-app-whitelist.yaml": role_file(
                ctx,
                "files/crowdsec-authenticated-app-whitelist.yaml",
                role="crowdsec",
            )
            + "\n",
        },
    )


def livesync_gate(ctx: Context) -> Manifest:
    """The k8s edge's token gates: LiveSync's X-Sync-Token and the homelab-mcp bearer.

    One Secret, one file: the static config's file provider takes a single `filename:`
    (directory-watch double-parses Secret `..data` symlinks), so every token-gated router
    lives here. It is a Secret-mounted file-provider config, NOT an IngressRoute: the
    readonly kubeconfig can read CRDs but is RBAC-denied Secrets, so a token in a CRD would
    be readable.

    Router semantics:
      - a request without the matching token matches NO router for the host and 404s
        before CouchDB; CouchDB's require_valid_user is the second layer
      - /_utils carve-out at priority 200 on the LAN name only, behind Authelia (k8s portal,
        same cookie domain)
      - the probe router is LAN-only by construction (.local host, no public sibling) and
        exists so ONE probe exercises edge to CouchDB end-to-end (blackbox-extra's
        `http_401` module expects its 401)

    The `deploy-ui-key` middleware sets the header deploy-ui.service checks on each write.
    The deploy-ui route names it as `deploy-ui-key@file`.

    Middleware and TLS-option refs are provider-qualified (@kubernetescrd): a file-provider
    router referencing CRD objects needs the namespace-prefixed form, as the entrypoint
    middlewares in the static config do.
    """
    return opaque_secret(
        ctx,
        "traefik-livesync-gate",
        {"livesync-gate.yml": payload(ctx, "config/livesync-gate.yml.j2")},
    )


def origin_pull_ca(ctx: Context) -> Manifest:
    """The CA that the `cloudflare-origin-pull` option verifies a client with.

    A Secret is the only shape `clientAuth.secretNames` reads, and the content is public.
    `tls.ca` is the key Traefik's CRD provider reads first. A Secret without it builds the
    option with no CA, which fails every handshake on the public names while the traefik pod
    stays healthy.
    """
    return opaque_secret(
        ctx,
        ORIGIN_PULL_CA,
        {"tls.ca": role_file(ctx, "files/cloudflare-origin-pull-ca.crt") + "\n"},
    )
