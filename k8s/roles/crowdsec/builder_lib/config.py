"""The two Secrets the LAPI pod reads."""

from renderer.builders.payload import opaque_secret, role_file
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import key_ciphertext_digest


def config_secret(ctx: Context) -> Manifest:
    """`crowdsec-config`: the engine's seed files.

    CrowdSec merges `config.yaml.local` over `config.yaml`. Every machine is added inside
    the pod, by `lapi-register` or the entrypoint, so no caller needs `POST /v1/watchers`
    from outside it.
    """
    port = ctx["crowdsec_k8s_appsec_port"]
    return opaque_secret(
        ctx,
        "crowdsec-config",
        {
            "config.yaml.local": (
                "api:\n  server:\n    disable_remote_lapi_registration: true\n"
            ),
            "acquis.yaml": (
                "source: appsec\n"
                f"listen_addr: 0.0.0.0:{port}\n"
                "appsec_config: crowdsecurity/appsec-default\n"
                "name: k8s-traefik-appsec\n"
                "labels:\n  type: appsec\n"
            ),
            "profiles.yaml": role_file(ctx, "files/crowdsec-profiles.yaml") + "\n",
        },
    )


def env_secret(ctx: Context) -> Manifest:
    """`crowdsec-env`: the bouncer key and the in-pod agent's identity.

    `BOUNCER_KEY_<name>` pre-registers a bouncer on LAPI init, and
    `AGENT_USERNAME`/`AGENT_PASSWORD` is the in-pod agent's identity. The `lapi-register`
    initContainer registers every other machine.

    The bouncer's name ends in a digest of the key's ciphertext. The entrypoint registers a key
    only under a name no row has and never updates a row, so a rotated key takes a new name and
    the engine's first start accepts it.

    No key for a dead bouncer (attack surface). Removing an env does NOT deregister one the
    entrypoint already created: run `cscli bouncers delete <name>` in the pod.
    """
    digest = key_ciphertext_digest(ctx, "crowdsec_k8s_bouncer_api_key")[:8]
    return opaque_secret(
        ctx,
        "crowdsec-env",
        {
            f"BOUNCER_KEY_k8straefik_{digest}": f"{ctx['crowdsec_k8s_bouncer_api_key']}",
            "AGENT_USERNAME": ctx["crowdsec_k8s_engine_machine"],
            "AGENT_PASSWORD": f"{ctx['crowdsec_k8s_agent_password']}",
        },
    )
