"""cloudflare-ddns-direct keeps the DNS-only records the UDP endpoints name.

Cloudflare's proxy carries no UDP, so every wg-easy client config and the Valheim server
need records that resolve to the WAN address itself and follow it.
"""

from _k8s_render import host_context, rendered_role_docs


def _direct_env() -> dict[str, str]:
    (container,) = next(
        doc["spec"]["template"]["spec"]["containers"]
        for _role, _name, doc in rendered_role_docs("cloudflare-ddns")
        if doc["kind"] == "Deployment"
        and doc["metadata"]["name"] == "cloudflare-ddns-direct"
    )
    return {entry["name"]: entry["value"] for entry in container["env"]}


def test_the_direct_updater_keeps_valheim_and_wireguard_dns_only():
    domain = host_context()["domain"]
    env = _direct_env()
    assert set(env["DOMAINS"].split(",")) == {
        f"valheim.{domain}",
        f"wireguard.{domain}",
    }
    assert env["PROXIED"] == "false"
