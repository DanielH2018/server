"""The two Secrets the LAPI pod and the node agents read."""

from renderer.builders.payload import opaque_secret, payload, role_file
from renderer.builders.role import Context, Manifest


def config_secret(ctx: Context) -> Manifest:
    """`crowdsec-config`: the engine's seed files, which the node agents mount too.

    A Secret because `discord.yaml` embeds the webhook URL and the MapQuest key. The traefik
    and authelia Secrets read the same whitelist files from `files/`.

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
            "whitelist.yaml": role_file(ctx, "files/crowdsec-whitelist.yaml") + "\n",
            "trusted-remote-whitelist.yaml": (
                role_file(ctx, "files/crowdsec-trusted-remote-whitelist.yaml") + "\n"
            ),
            "discord.yaml": payload(ctx, "config/crowdsec-discord.yaml.j2"),
        },
    )


def env_secret(ctx: Context) -> Manifest:
    """`crowdsec-env`: the bouncer key and the in-pod agent's identity.

    `BOUNCER_KEY_<name>` pre-registers a bouncer on LAPI init, and
    `AGENT_USERNAME`/`AGENT_PASSWORD` is the in-pod agent's identity. The `lapi-register`
    initContainer registers every other machine.

    No key for a dead bouncer (attack surface). Removing an env does NOT deregister one the
    entrypoint already created: run `cscli bouncers delete <name>` in the pod.
    """
    return opaque_secret(
        ctx,
        "crowdsec-env",
        {
            "BOUNCER_KEY_k8straefik": f"{ctx['crowdsec_k8s_bouncer_api_key']}",
            "AGENT_USERNAME": ctx["crowdsec_k8s_engine_machine"],
            "AGENT_PASSWORD": f"{ctx['crowdsec_k8s_agent_password']}",
        },
    )
