"""The rendered `docs-refresh` component: the generated-docs refresh in daniel-box's package.

`initial_setup` installed the refresh as a cron and `k8s_host_files` created the docs
site directory. These tests hold what the move carries: a unit that loads no credential because it has no
Kuma push, the `+` ExecStartPre that creates the directories as root for a service
that runs as `sys_user`, the tmpfiles line that equals docs' `docs_host_site_dir`, the timer's
slots, and the legacy entries.

Run: uv run pytest hosts/lib/tests/components/test_docs_refresh_component.py
"""

import re

import pytest
from _checkout_package import render_daniel_box

from lib import yaml_fast
from _component_contract import component_contract
from lib.estate import REPO_INVENTORY
from lib.json_types import as_object
from lib.render_context import render_context
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/docs-refresh"
TMPFILES = "/usr/lib/tmpfiles.d/homelab-docs-site.conf"
CONTRACT_PARTS = (
    "Scope:",
    "Mode:",
    "Abort valves:",
    "Authoritative sources:",
    "Required evidence:",
    "Next-run review:",
)


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(tmp_path_factory.mktemp("docs-refresh"), "docs-refresh")


def _text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def _user() -> str:
    return render_context(None, "daniel-box", inventory=REPO_INVENTORY)["sys_user"]


def tmpfiles_paths(text: str) -> dict[str, str]:
    """{path: mode} for each `d` line of a tmpfiles.d file."""
    rows = (line.split() for line in text.splitlines() if line.startswith("d "))
    return {row[1]: row[2] for row in rows}


def site_dir_problems(tmpfiles: str, docs_default: str, user: str) -> list[str]:
    """Why the tmpfiles file does not create the directory docs mounts, [] when it does."""
    expected = docs_default.replace("{{ sys_user }}", user)
    paths = tmpfiles_paths(tmpfiles)
    if expected not in paths:
        return [f"no `d` line for {expected}; the file creates {sorted(paths)}"]
    if paths[expected] != "0755":
        return [f"{expected} has mode {paths[expected]}, want 0755"]
    return []


def test_the_script_and_tmpfiles_install_and_the_timer_is_linked(package):
    assert package.files[SCRIPT][1] == 0o755
    assert TMPFILES in package.files
    assert "homelab-docs-refresh.timer" in package.enable_links()


def test_the_package_installs_the_node_the_js_test_modules_run(package):
    assert "nodejs" in package.depends


def test_the_service_creates_directories_as_root_and_runs_as_sys_user(package):
    unit = _text(package, f"{UNITS}/homelab-docs-refresh.service")
    assert f"User={_user()}\n" in unit
    assert f"ExecStartPre=+/usr/bin/systemd-tmpfiles --create {TMPFILES}\n" in unit
    assert f"ExecStart={SCRIPT}\n" in unit
    assert "ProtectHome" not in unit


def test_the_service_path_reaches_the_sbin_tools_after_the_crons_own_directories(
    package,
):
    unit = _text(package, f"{UNITS}/homelab-docs-refresh.service")
    path = re.search(r"^Environment=PATH=(\S+)$", unit, re.M)
    assert path, "the service sets no PATH"
    dirs = path.group(1).split(":")
    assert dirs[:3] == ["/usr/local/bin", "/usr/bin", "/bin"]
    assert "/usr/sbin" in dirs


def test_the_tmpfiles_file_creates_the_directory_docs_mounts_and_the_stamp_directory(
    package,
):
    docs: dict = as_object(
        yaml_fast.safe_load((REPO / "k8s/roles/docs/defaults/main.yml").read_text()),
        "docs defaults/main.yml",
    )
    tmpfiles = _text(package, TMPFILES)
    assert site_dir_problems(tmpfiles, docs["docs_host_site_dir"], _user()) == []
    assert "/var/lib/homelab/docs-refresh.d" in tmpfiles_paths(tmpfiles)
    # The script's SITE_DIR is a third copy of the same path.
    script = _text(package, SCRIPT)
    assert f'SITE_DIR="/home/{_user()}/docs-site"' in script


def test_a_tmpfiles_file_for_another_directory_is_flagged(package):
    wrong = _text(package, TMPFILES).replace("docs-site", "elsewhere")
    assert site_dir_problems(wrong, "/home/{{ sys_user }}/docs-site", _user()) == [
        f"no `d` line for /home/{_user()}/docs-site; the file creates "
        f"{sorted(tmpfiles_paths(wrong))}"
    ]


def test_the_timer_keeps_the_crons_two_slots(package):
    timer = _text(package, f"{UNITS}/homelab-docs-refresh.timer")
    assert re.search(r"^OnCalendar=\*-\*-\* 06,18:17:00$", timer, re.M)


def test_the_claude_md_carries_the_contract():
    contract = component_contract("docs-refresh")
    assert [part for part in CONTRACT_PARTS if part not in contract] == []
