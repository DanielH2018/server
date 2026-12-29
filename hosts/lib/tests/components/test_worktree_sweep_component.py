"""The rendered `worktree-sweep` component: the weekly git object-store repair.

These tests hold the unit that runs the script as `sys_user`, and what that unit reports. The
script's exit code is run in
`hosts/tests/repo_crons/test_worktree_sweep_cron_reports_its_exit.py`.

Run: uv run pytest hosts/lib/tests/components/test_worktree_sweep_component.py
"""

import re

import pytest
from _checkout_package import render_daniel_box

from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/worktree-sweep"


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(
        tmp_path_factory.mktemp("worktree-sweep"), "worktree-sweep"
    )


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _user() -> str:
    return render_context(None, "daniel-box", inventory=REPO_INVENTORY)["sys_user"]


def test_the_service_runs_the_script_as_sys_user_and_logs_under_its_old_tag(package):
    unit = _text(package, f"{UNITS}/homelab-worktree-sweep.service")
    assert f"User={_user()}\n" in unit
    assert f"ExecStart={SCRIPT}\n" in unit
    assert "SyslogIdentifier=worktree-sweep\n" in unit
    assert "ProtectHome" not in unit


def test_the_service_reports_a_clean_run_and_pages_a_failed_one(package):
    unit = _text(package, f"{UNITS}/homelab-worktree-sweep.service")
    assert "\nOnFailure=homelab-alert@%n.service\n" in unit
    assert re.search(
        r"^ExecStartPost=\+.*write_check_textfile worktree-sweep 1 .* 612000 ",
        unit,
        re.M,
    )
