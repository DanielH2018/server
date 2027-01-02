"""The rendered `backprop` component, and the link and page of each daniel-box job no check watches.

Run: uv run pytest hosts/lib/tests/components/test_backprop_component.py
"""

import _host_packages
import pytest

from lib.estate import REPO_INVENTORY
from renderer.renderer_lib.context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-box")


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


@pytest.mark.parametrize(
    ("job", "line"),
    [
        pytest.param("backprop", "X-HomelabRerun=yes", id="weekly-backprop"),
        # No marker: a second run would count as the next failed run and clear the failure.
        pytest.param("board-sync", "Type=oneshot", id="hourly-board-sync"),
        pytest.param(
            "promote-window-end",
            "OnFailure=homelab-alert@%n.service",
            id="promotion-after-the-window",
        ),
    ],
)
def test_each_job_without_a_check_is_enabled_on_daniel_box(package, job, line):
    assert f"homelab-{job}.timer" in package.enable_links()
    assert f"\n{line}\n" in _text(package, f"homelab-{job}.service")
