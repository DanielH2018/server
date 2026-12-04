"""Every node's registries.yaml names a mirror for ghcr.io, lscr.io and docker.io.

Without the entry, containerd pulls straight from the upstream, the mirror holds nothing, and
nut cannot cold-start during a WAN outage. daniel-server pulls through zot's pinned ClusterIP,
each upstream rewritten under zot's prefix for it. daniel-box still pulls through the registry
role's mirrors on their loopback hostPorts. Each node's host package ships its copy.
"""

import json
from functools import cache

import pytest
from _k8s_render import render_role_template
from lib import yaml_fast

from lib.estate import shared_vars
from renderer.renderer_lib import host as host_mode

VARS = shared_vars()


@cache
def _mirrors(host: str) -> dict:
    """The mirrors in the registries.yaml the host's package ships (k3s-server or k3s-agent)."""
    rendered = host_mode.render_host(host).files["/etc/rancher/k3s/registries.yaml"][0]
    return yaml_fast.safe_load(rendered)["mirrors"]


@pytest.mark.parametrize(("host", "address"), [("daniel-box", "localhost")])
def test_ghcr_is_mirrored_through_the_registry(host, address):
    endpoint = f"http://{address}:{VARS.get('k8s_registry_ghcr_mirror_port')}"
    mirrors = _mirrors(host)
    ghcr = mirrors.get("ghcr.io")
    assert ghcr, f"{host}'s registries.yaml mirrors only {sorted(mirrors)}"
    assert ghcr["endpoint"] == [endpoint], ghcr


@pytest.mark.parametrize(("host", "address"), [("daniel-box", "localhost")])
def test_lscr_is_mirrored_through_the_ghcr_mirror(host, address):
    """lscr.io serves ghcr.io's repositories under ghcr.io's token realm (#6257)."""
    endpoint = f"http://{address}:{VARS['k8s_registry_ghcr_mirror_port']}"
    lscr = _mirrors(host).get("lscr.io")
    assert lscr, f"{host}'s registries.yaml has no lscr.io mirror"
    assert lscr["endpoint"] == [endpoint], lscr


@pytest.mark.parametrize(("host", "address"), [("daniel-box", "localhost")])
def test_docker_hub_is_mirrored_through_its_own_mirror(host, address):
    """docker.io pulls go to the dockerhub-mirror's port, not the ghcr.io proxy's (#6257)."""
    port = VARS.get("k8s_registry_dockerhub_mirror_port")
    assert port and port != VARS["k8s_registry_ghcr_mirror_port"], port
    docker = _mirrors(host).get("docker.io")
    assert docker, f"{host}'s registries.yaml has no docker.io mirror"
    assert docker["endpoint"] == [f"http://{address}:{port}"], docker


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("daniel-box", "localhost"),
        ("daniel-server", VARS["k8s_registry_cluster_ip"]),
    ],
)
def test_the_push_store_mirror_keeps_its_endpoint(host, address):
    """The ghcr.io entry is beside the push store's, not in place of it."""
    port = VARS["k8s_registry_port"]
    push = _mirrors(host).get(f"localhost:{port}")
    assert push, f"{host}'s registries.yaml lost the push store's mirror"
    assert push["endpoint"] == [f"http://{address}:{port}"], push


def _zot_sync_prefixes() -> dict[str, str]:
    """Each upstream URL zot syncs, and the prefix its sync config stores it under."""
    docs = yaml_fast.safe_load_all(render_role_template("zot", "deployment.yaml.j2"))
    (config_map,) = [d for d in docs if d and d["kind"] == "ConfigMap"]
    registries = json.loads(config_map["data"]["config.json"])["extensions"]["sync"][
        "registries"
    ]
    return {r["urls"][0]: r["content"][0]["destination"].strip("/") for r in registries}


def test_daniel_server_pulls_each_upstream_through_zot_under_its_sync_prefix():
    """The rewrite must land where zot's sync puts the upstream, or every pull misses."""
    endpoint = f"http://{VARS['k8s_zot_cluster_ip']}:{VARS['k8s_zot_port']}"
    mirrors = _mirrors("daniel-server")
    prefixes = _zot_sync_prefixes()
    assert {"ghcr.io", "lscr.io", "docker.io"} <= set(mirrors), sorted(mirrors)
    for upstream in VARS["k8s_zot_upstreams"]:
        mirror = mirrors[upstream["host"]]
        assert mirror["endpoint"] == [endpoint], mirror
        assert mirror["rewrite"] == {"^(.*)$": f"{prefixes[upstream['url']]}/$1"}, (
            mirror
        )
