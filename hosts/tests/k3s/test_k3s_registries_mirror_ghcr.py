"""Every node's registries.yaml pulls ghcr.io, lscr.io and docker.io through zot.

Without the entry, containerd pulls straight from the upstream, zot holds nothing, and nut
cannot cold-start during a WAN outage. Each upstream is rewritten under zot's prefix for it.
daniel-box, which runs zot, reaches it on the loopback hostPort; daniel-server on its pinned
ClusterIP. Each node's host package ships its copy.
"""

import json
from functools import cache

import pytest
from _k8s_render import render_role_template
from lib import yaml_fast

from lib.estate import shared_vars
from lib.json_types import as_object
from renderer.renderer_lib import host as host_mode

VARS = shared_vars()


@cache
def _mirrors(host: str) -> dict:
    """The mirrors in the registries.yaml the host's package ships (k3s-server or k3s-agent)."""
    rendered = host_mode.render_host(host).files["/etc/rancher/k3s/registries.yaml"][0]
    registries: dict = as_object(yaml_fast.safe_load(rendered), "registries.yaml")
    return registries["mirrors"]


def _zot_sync_prefixes() -> dict[str, str]:
    """Each upstream URL zot syncs, and the prefix its sync config stores it under."""
    docs: list[dict] = [
        as_object(d, "zot deployment.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("zot", "deployment.yaml.j2")
        )
        if d
    ]
    (config_map,) = [d for d in docs if d["kind"] == "ConfigMap"]
    registries = json.loads(config_map["data"]["config.json"])["extensions"]["sync"][
        "registries"
    ]
    return {r["urls"][0]: r["content"][0]["destination"].strip("/") for r in registries}


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("daniel-box", "localhost"),
        ("daniel-server", VARS["k8s_zot_cluster_ip"]),
    ],
)
def test_each_node_pulls_each_upstream_through_zot_under_its_sync_prefix(host, address):
    """The rewrite must land where zot's sync puts the upstream, or every pull misses."""
    endpoint = f"http://{address}:{VARS['k8s_zot_port']}"
    mirrors = _mirrors(host)
    prefixes = _zot_sync_prefixes()
    assert set(mirrors) == {"ghcr.io", "lscr.io", "docker.io"}, sorted(mirrors)
    for upstream in VARS["k8s_zot_upstreams"]:
        mirror = mirrors[upstream["host"]]
        assert mirror["endpoint"] == [endpoint], mirror
        assert mirror["rewrite"] == {"^(.*)$": f"{prefixes[upstream['url']]}/$1"}, (
            mirror
        )
