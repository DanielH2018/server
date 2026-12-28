"""The updater keeps the DNS-only records the UDP endpoints name, and proxies the apex alone.

Cloudflare's proxy carries no UDP, so every wg-easy client config and the Valheim server
need records that resolve to the WAN address itself and follow it.
"""

from _k8s_render import host_context, rendered_role_docs


def _updater_env() -> dict[str, str]:
    (container,) = next(
        doc["spec"]["template"]["spec"]["containers"]
        for _role, _name, doc in rendered_role_docs("cloudflare-ddns")
        if doc["kind"] == "Deployment"
    )
    return {entry["name"]: entry["value"] for entry in container["env"]}


def test_the_updater_keeps_valheim_and_wireguard_dns_only():
    domain = host_context()["domain"]
    env = _updater_env()
    assert set(env["DOMAINS"].split(",")) == {
        domain,
        f"valheim.{domain}",
        f"wireguard.{domain}",
    }
    # favonia's expression language: true for the exact name, false for every other.
    assert env["PROXIED"] == f"is({domain})"
