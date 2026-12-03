"""The rendered `backprop` component: the weekly production-backprop run in daniel-box's package.

Run: uv run pytest hosts/lib/tests/components/test_backprop_component.py
"""

import pytest
import yaml
from _checkout_package import render_daniel_box

from _component_contract import component_contract
from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

PACKAGE = REPO / "hosts" / "daniel-box" / "package.yml"
UNITS = "/usr/lib/systemd/system"
CONTRACT_PARTS = (
    "Scope / exclusions:",
    "Mode (explicit and reversible):",
    "Authoritative sources:",
    "Abort valves:",
    "Required evidence",
    "Next-run review:",
)


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(tmp_path_factory.mktemp("backprop"), "backprop")


def _text(package: host_mode.Package, name: str) -> str:
    return package.files[f"{UNITS}/{name}"][0].decode()


def test_the_service_files_findings_as_sys_user_in_the_primary_checkout(package):
    user = render_context(None, "daniel-box", inventory=REPO_INVENTORY)["sys_user"]
    unit = _text(package, "homelab-backprop.service")
    assert f"User={user}\n" in unit
    assert f"WorkingDirectory=/home/{user}/server\n" in unit
    assert (
        f"ExecStart=/home/{user}/.local/bin/uv run --quiet python "
        "scripts/dev/backprop.py all --file-findings\n"
    ) in unit


def test_a_failed_run_pages_and_the_service_loads_no_credential(package):
    unit = _text(package, "homelab-backprop.service")
    assert "OnFailure=homelab-alert@%n.service\n" in unit
    assert "Credential" not in unit


def test_daniel_box_ships_the_component_beside_the_alert_it_pages_through():
    components = yaml.safe_load(PACKAGE.read_text())["components"]
    assert {"backprop", "failure-alert"} <= set(components)


def test_the_timer_fires_weekly_and_is_linked(package):
    assert "OnCalendar=Mon *-*-* 23:53:00\n" in _text(package, "homelab-backprop.timer")
    assert "homelab-backprop.timer" in package.enable_links()


def test_the_claude_md_carries_the_contract():
    contract = component_contract("backprop")
    assert [part for part in CONTRACT_PARTS if part not in contract] == []
