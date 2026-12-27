"""daniel-box's package carries the TFT dev page behind tft-dev.local.

Run: uv run pytest hosts/lib/tests/host_baselines/test_tft_dev_component.py
"""

import json

import pytest

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

HOST = "daniel-box"
PORT = as_object(
    yaml_fast.safe_load(
        (REPO / "hosts/components/tft-dev/defaults/main.yml").read_text()
    ),
    "defaults/main.yml",
)["tft_dev_port"]


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host(HOST)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, HOST, inventory=REPO_INVENTORY)


def test_the_port_admits_the_pod_cidr_and_both_nodes_and_never_the_lan(
    manifest, context
):
    nodes = {context["server_ip"], context["hosts"]["daniel-server"]["server_ip"]}
    rules = [r for r in manifest["ufw"]["rules"] if f"port {PORT} " in r["spec"]]
    sources = {r["spec"].split()[2] for r in rules}

    assert sources == {context["k3s_pod_cidr"]} | nodes
    assert context["lan_subnet"] not in sources
