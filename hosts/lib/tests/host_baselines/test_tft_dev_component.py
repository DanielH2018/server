"""daniel-box's package carries the TFT dev page behind tft-dev.local.

Run: uv run pytest hosts/lib/tests/host_baselines/test_tft_dev_component.py
"""

import json
import shutil
import subprocess

import _host_packages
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
    return _host_packages.package(HOST)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, HOST, inventory=REPO_INVENTORY)


def test_the_page_sees_three_read_only_paths_of_the_home_directory(package, context):
    unit = package.files["/usr/lib/systemd/system/homelab-tft-dev.service"][0].decode()
    settings = [line.split("=", 1) for line in unit.splitlines() if "=" in line]
    home = f"/home/{context['sys_user']}"

    assert ["ProtectHome", "tmpfs"] in settings
    assert {value for key, value in settings if key.startswith("Bind")} == {
        f"{home}/tft-assistant",
        f"{home}/.local/share/uv/python",
        f"{home}/.kube/config",
    }
    assert not {key for key, _ in settings} & {"BindPaths", "ReadWritePaths"}


def test_the_port_admits_the_pod_cidr_and_both_nodes_and_never_the_lan(
    manifest, context
):
    nodes = {context["server_ip"], context["hosts"]["daniel-server"]["server_ip"]}
    rules = [r for r in manifest["ufw"]["rules"] if f"port {PORT} " in r["spec"]]
    sources = {r["spec"].split()[2] for r in rules}

    assert sources == {context["k3s_pod_cidr"]} | nodes
    assert context["lan_subnet"] not in sources


# Loads the rule as polkitd does, then asks it about each (user, unit, verb) it is handed.
_POLKIT_HARNESS = """
const polkit = {addRule: (rule) => (polkit.rule = rule), Result: {YES: "yes"}};
eval(process.argv[1]);
const asks = JSON.parse(process.argv[2]);
console.log(JSON.stringify(asks.map(([user, unit, verb]) => polkit.rule(
    {id: "org.freedesktop.systemd1.manage-units", lookup: (key) => ({unit, verb})[key]},
    {user},
) === "yes")));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_deploy_user_may_restart_the_page_and_nothing_else(package, context):
    rule = package.files["/usr/share/polkit-1/rules.d/50-tft-dev-restart.rules"][0]
    user, unit = context["sys_user"], "homelab-tft-dev.service"
    asks = [
        (user, unit, "restart"),
        ("claude", unit, "restart"),
        (user, unit, "stop"),
        (user, "homelab-k3s-restart.service", "restart"),
    ]

    out = subprocess.run(
        ["node", "-e", _POLKIT_HARNESS, rule.decode(), json.dumps(asks)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout

    assert json.loads(out) == [True, False, False, False]
