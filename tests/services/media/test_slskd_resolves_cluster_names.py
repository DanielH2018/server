"""slskd's tunnel resolves through CoreDNS, so Soularr can reach Lidarr's Service by name.

With wg0 up, wg-quick points the pod's whole resolv.conf at the tunnel's DNS server. Mullvad's
default resolver knows no cluster names, and Soularr failed every poll with
`Failed to resolve 'lidarr.homelab.svc.cluster.local'` until slskd passed CoreDNS's address.
qbittorrent looks up no cluster name and keeps Mullvad's resolver.
"""

from _helpers import K8S_ROLES, load_yaml
from lib import yaml_fast
from lib.json_types import as_object
from lib.render_context import render_context
from lib.guard_jinja_env import register_ansible_filters
from lib.k8s_roles import k8s_entries

from lib.k8s_yaml import install_lookup
from lib.render_guard import make_env
from lib.repo_paths import SHARED_TPL

ROLES = K8S_ROLES


def _sidecar_env(role: str) -> dict[str, str]:
    ctx = render_context(
        ROLES / role,
        overrides={"container_item": k8s_entries()[role]},
        strict=False,
    )
    env = make_env([ROLES / role / "templates", SHARED_TPL])
    install_lookup(env, ctx)
    register_ansible_filters(env)
    docs: list[dict] = [
        as_object(d, f"{role} deployment.yaml")
        for d in yaml_fast.safe_load_all(
            env.get_template("deployment.yaml.j2").render(**ctx)
        )
        if d
    ]
    [deployment] = [d for d in docs if d.get("kind") == "Deployment"]
    [sidecar] = [
        c
        for c in deployment["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "wireguard"
    ]
    return {e["name"]: e.get("value") for e in sidecar["env"]}


def test_slskds_tunnel_resolves_through_coredns():
    coredns: dict = as_object(
        load_yaml(ROLES / "coredns" / "defaults" / "main.yml"), "defaults/main.yml"
    )
    assert _sidecar_env("slskd")["MULLVAD_DNS"] == coredns["coredns_cluster_ip"]


def test_qbittorrents_tunnel_keeps_mullvads_resolver():
    assert "MULLVAD_DNS" not in _sidecar_env("qbittorrent")
