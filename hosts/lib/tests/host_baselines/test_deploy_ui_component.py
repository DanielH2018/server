"""daniel-box's package carries the deploy UI daemon with its in-flight panel.

The daemon's behaviour has its own tests under `hosts/components/deploy-ui/tests/`. These hold
the unit and its enable link, the restart on a changed file, and the port's ufw allows.

Run: uv run pytest hosts/lib/tests/host_baselines/test_deploy_ui_component.py
"""

import json

import _host_packages
import pytest

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

HOST = "daniel-box"
UNIT = "/usr/lib/systemd/system/deploy-ui.service"
DEFAULTS: dict = as_object(
    yaml_fast.safe_load(
        (REPO / "hosts/components/deploy-ui/defaults/main.yml").read_text()
    ),
    "defaults/main.yml",
)


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package(HOST)


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


@pytest.fixture(scope="module")
def context() -> dict:
    return render_context(None, HOST, inventory=REPO_INVENTORY)


def _port_rules(manifest) -> list[dict]:
    port = f"port {DEFAULTS['deploy_ui_port']} "
    return [r for r in manifest["ufw"]["rules"] if port in r["spec"]]


def test_the_daemon_runs_from_the_package_as_the_operator_on_the_hosts_address(
    package, manifest, context
):
    unit = package.files[UNIT][0].decode()
    assert f"User={context['sys_user']}\n" in unit
    assert f"Environment=DEPLOY_UI_BIND={context['server_ip']}\n" in unit
    assert f"Environment=DEPLOY_UI_PORT={DEFAULTS['deploy_ui_port']}\n" in unit
    assert f"{DEFAULTS['deploy_ui_dir']}/deploy_ui.py\n" in unit
    assert "SyslogIdentifier=deploy-ui\n" in unit, "syslog would tag the daemon `uv`"
    assert "SuccessExitStatus=143\n" in unit, "a normal stop reads as a failure"
    assert f"{DEFAULTS['deploy_ui_dir']}/deploy_ui.py" in package.files
    assert "deploy-ui.service" in manifest["enable_links"]


def test_a_changed_python_file_restarts_the_daemon_is_clean(package, manifest):
    # fact: hosts/components/deploy-ui/CLAUDE.md#A new Python file needs `activate: "try-restart:deploy-ui.service"`, or the daemon keeps the old code
    code = [
        dst
        for dst in package.files
        if dst.startswith(DEFAULTS["deploy_ui_dir"] + "/") and dst.endswith(".py")
    ]
    assert f"{DEFAULTS['deploy_ui_dir']}/deploy_ui.py" in code
    assert {p: manifest["activations"].get(p) for p in code} == dict.fromkeys(
        code, "try-restart:deploy-ui.service"
    )


def test_the_port_admits_the_pod_cidr_and_both_nodes_and_never_the_lan(
    manifest, context
):
    nodes = {context["server_ip"], context["hosts"]["daniel-server"]["server_ip"]}
    sources = {r["spec"].split()[2] for r in _port_rules(manifest)}
    assert sources == {context["k3s_pod_cidr"]} | nodes
    assert context["lan_subnet"] not in sources
