"""The rendered `docs-refresh` component: the generated-docs refresh in daniel-box's package.

These tests hold the `+` ExecStartPre that creates the directories as root for a service that runs
as `sys_user`, and the tmpfiles line for `docs_host_site_dir`.

Run: uv run pytest hosts/lib/tests/components/test_docs_refresh_component.py
"""

import pytest
from _checkout_package import render_daniel_box

from lib.estate import REPO_INVENTORY, shared_vars
from renderer.renderer_lib.context import render_context
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
SCRIPT = "/usr/lib/homelab/docs-refresh"
TMPFILES = "/usr/lib/tmpfiles.d/homelab-docs-site.conf"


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


def test_the_service_creates_directories_as_root_and_runs_as_sys_user(package):
    unit = _text(package, f"{UNITS}/homelab-docs-refresh.service")
    assert f"User={_user()}\n" in unit
    assert f"ExecStartPre=+/usr/bin/systemd-tmpfiles --create {TMPFILES}\n" in unit
    assert f"ExecStart={SCRIPT}\n" in unit
    assert "ProtectHome" not in unit


def test_the_tmpfiles_file_creates_the_directory_docs_mounts_and_the_stamp_directory(
    package,
):
    tmpfiles = _text(package, TMPFILES)
    assert (
        site_dir_problems(tmpfiles, shared_vars()["docs_host_site_dir"], _user()) == []
    )
    assert "/var/lib/homelab/docs-refresh.d" in tmpfiles_paths(tmpfiles)
    script = _text(package, SCRIPT)
    assert f'SITE_DIR="/home/{_user()}/docs-site"' in script


def test_a_tmpfiles_file_for_another_directory_is_flagged(package):
    wrong = _text(package, TMPFILES).replace("docs-site", "elsewhere")
    assert site_dir_problems(wrong, "/home/{{ sys_user }}/docs-site", _user()) == [
        f"no `d` line for /home/{_user()}/docs-site; the file creates "
        f"{sorted(tmpfiles_paths(wrong))}"
    ]
