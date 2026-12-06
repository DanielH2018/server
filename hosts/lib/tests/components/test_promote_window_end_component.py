"""The rendered `promote-window-end` component: the end-of-window promote dispatch on daniel-box.

Run: uv run pytest hosts/lib/tests/components/test_promote_window_end_component.py
"""

import re

import pytest
import yaml
from _checkout_package import render_daniel_box

from _component_contract import component_contract
from deploy_tools import promotion_window
from deploy_tools.promote_lib import reboot_window
from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

PACKAGE = REPO / "hosts" / "daniel-box" / "package.yml"
UNITS = "/usr/lib/systemd/system"
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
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
    return render_daniel_box(
        tmp_path_factory.mktemp("promote-window-end"), "promote-window-end"
    )


def _text(package: host_mode.Package, name: str) -> str:
    return package.files[f"{UNITS}/{name}"][0].decode()


def test_the_timer_fires_at_the_minute_promote_yml_s_cron_names(package):
    found = re.findall(
        r"^OnCalendar=(\w{3}) \*-\*-\* (\d\d):(\d\d):00 UTC$",
        _text(package, "homelab-promote-window-end.timer"),
        re.M,
    )
    assert len(found) == 1
    day, hour, minute = found[0]
    cron = promotion_window.end_cron(reboot_window.read_schedule(REPO))
    assert f"{int(minute)} {int(hour)} * * {DAYS.index(day)}" == cron
    assert "Persistent=false\n" in _text(package, "homelab-promote-window-end.timer")
    assert "homelab-promote-window-end.timer" in package.enable_links()


def test_the_service_dispatches_as_sys_user_and_pages_on_failure(package):
    user = render_context(None, "daniel-box", inventory=REPO_INVENTORY)["sys_user"]
    unit = _text(package, "homelab-promote-window-end.service")
    assert f"User={user}\n" in unit
    assert "OnFailure=homelab-alert@%n.service\n" in unit
    assert "ExecStart=/usr/lib/homelab/promote-window-end\n" in unit
    assert "Credential" not in unit


def test_daniel_box_ships_the_component_beside_the_alert_it_pages_through():
    components = yaml.safe_load(PACKAGE.read_text())["components"]
    assert {"promote-window-end", "failure-alert"} <= set(components)


def test_the_claude_md_carries_the_contract():
    contract = component_contract("promote-window-end")
    assert [part for part in CONTRACT_PARTS if part not in contract] == []
