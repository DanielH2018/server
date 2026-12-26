"""daniel-box's package carries the TFT dev page behind tft-dev.local.

Run: uv run pytest hosts/lib/tests/host_baselines/test_tft_dev_component.py
"""

import json
import re
import shlex

import pytest

from lib import yaml_fast
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from lib.proc_testing import fake_bin, run
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

HOST = "daniel-box"
UNIT = "/usr/lib/systemd/system/homelab-tft-dev.service"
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


def test_the_page_runs_from_the_operators_checkout_on_the_hosts_address(
    package, manifest, context
):
    unit = package.files[UNIT][0].decode()
    checkout = f"/home/{context['sys_user']}/tft-assistant"

    assert f"User={context['sys_user']}\n" in unit
    assert f"WorkingDirectory={checkout}\n" in unit
    assert f"ConditionPathExists={checkout}/pyproject.toml\n" in unit
    assert f"tft dev --host {context['server_ip']} --port {PORT} " in unit
    assert (
        f"$$(kubectl -n {context['k8s_namespace']} get service tft-assistant" in unit
    ), "systemd reads a single $ as its own variable"
    assert "SuccessExitStatus=143\n" in unit, "a normal stop reads as a failure"
    assert "homelab-tft-dev.service" in manifest["enable_links"]


@pytest.mark.parametrize(
    ("kubectl", "succeeds", "sources"),
    [
        ("printf 10.43.0.7", True, ["http://10.43.0.7:8080"]),
        ("echo 'the connection was refused' >&2; exit 1", False, []),
    ],
    ids=["api-answers", "api-refuses"],
)
def test_the_page_starts_only_with_the_address_the_cluster_gave(
    package, tmp_path, kubectl, succeeds, sources
):
    """The unit can start before the API server answers, and Restart= acts on a failure only."""
    unit = package.files[UNIT][0].decode()
    stubs = fake_bin(tmp_path, kubectl=kubectl, uv='echo "$@"')
    [start] = re.findall(r"^ExecStart=(.*)$", unit, re.M)
    argv = shlex.split(start.replace("$$", "$"))
    argv[-1] = re.sub(r"/\S+/uv\b", str(stubs / "uv"), argv[-1])

    result = run(argv, stub_bin=stubs)

    assert "Restart=on-failure\n" in unit
    assert (result.returncode == 0) is succeeds
    assert re.findall(r"--source (\S+)", result.stdout) == sources


def test_the_port_admits_the_pod_cidr_and_both_nodes_and_never_the_lan(
    manifest, context
):
    nodes = {context["server_ip"], context["hosts"]["daniel-server"]["server_ip"]}
    rules = [r for r in manifest["ufw"]["rules"] if f"port {PORT} " in r["spec"]]
    sources = {r["spec"].split()[2] for r in rules}

    assert sources == {context["k3s_pod_cidr"]} | nodes
    assert context["lan_subnet"] not in sources
