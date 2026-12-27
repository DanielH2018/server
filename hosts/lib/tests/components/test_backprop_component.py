"""The rendered `backprop` component, and the link and page of each daniel-box job no check watches.

Run: uv run pytest hosts/lib/tests/components/test_backprop_component.py
"""

import pytest

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-box")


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
    ("job", "hook"),
    [
        # A homelab-retry@ instance starts the homelab-alert@ one when the second run fails.
        pytest.param("backprop", "retry", id="weekly-backprop"),
        pytest.param("board-sync", "alert", id="hourly-board-sync"),
        pytest.param("promote-window-end", "retry", id="promotion-after-the-window"),
    ],
)
def test_each_job_without_a_check_is_enabled_on_daniel_box_and_pages(
    package, job, hook
):
    assert f"homelab-{job}.timer" in package.enable_links()
    unit = _text(package, f"homelab-{job}.service")
    assert f"OnFailure=homelab-{hook}@%n.service\n" in unit
    for name in (hook, "alert"):
        assert f"{UNITS}/homelab-{name}@.service" in package.files
