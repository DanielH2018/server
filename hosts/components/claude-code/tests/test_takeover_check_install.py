"""What the takeover check wrapper ships and pins.

Run: uv run pytest hosts/components/claude-code/tests/test_takeover_check_install.py
"""

import shutil

import pytest
from _helpers import REPO, K8S_ROLES
from _setup_render import CLAUDE_CODE, render_component_text
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run as run_proc

ROLE = CLAUDE_CODE
WRAPPER = "/usr/local/sbin/homelab-takeover-check"
TOOLS = REPO / "hosts" / "packages" / "homelab-tools" / "package.yml"


def test_the_sudoers_template_grants_one_command_per_user() -> None:
    rendered = render_component_text(
        "claude-code",
        "claude-takeover-check.sudoers.j2",
        {"claude_code_takeover_check_users": ["ubuntu", "claude"]},
    )
    lines = [x for x in rendered.splitlines() if x and not x.startswith("#")]
    assert lines == [
        f"ubuntu ALL=(root) NOPASSWD: {WRAPPER}",
        f"claude ALL=(root) NOPASSWD: {WRAPPER}",
    ]
    assert rendered.count(WRAPPER) == 2


def test_the_sudoers_header_names_the_package_that_ships_it() -> None:
    rendered = render_component_text(
        "claude-code",
        "claude-takeover-check.sudoers.j2",
        {"claude_code_takeover_check_users": ["ubuntu"]},
    )
    assert rendered.splitlines()[0] == (
        "# Shipped by the homelab host package (hosts/components/claude-code). Do not edit."
    )


@pytest.mark.skipif(shutil.which("visudo") is None, reason="visudo is not installed")
def test_the_rendered_sudoers_file_passes_visudo(tmp_path) -> None:
    rendered = render_component_text(
        "claude-code",
        "claude-takeover-check.sudoers.j2",
        {"claude_code_takeover_check_users": ["ubuntu"]},
    )
    path = tmp_path / "claude-takeover-check"
    path.write_text(rendered)
    path.chmod(0o440)
    result = run_proc(["visudo", "-cf", str(path)])
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_defaults_leave_the_check_off_and_name_its_wrapper_and_state() -> None:
    defaults: dict = as_object(
        yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text()),
        "defaults/main.yml",
    )
    assert defaults["claude_code_takeover_check_wrapper"] == WRAPPER
    assert (
        defaults["claude_code_takeover_check_state_dir"]
        == "/var/lib/homelab-takeover-check"
    )
    assert defaults["claude_code_takeover_check_enabled"] is False
    # homelab-tools pins the flux CLI, so no second pin or copy directory may come back here.
    assert [
        k
        for k in defaults
        if k.startswith("claude_code_takeover_check_flux")
        or k == "claude_code_takeover_check_lib_dir"
    ] == []


def test_homelab_tools_pins_the_flux_the_cluster_runs() -> None:
    flux_defaults: dict = as_object(
        yaml_fast.safe_load((K8S_ROLES / "flux" / "defaults" / "main.yml").read_text()),
        "flux defaults/main.yml",
    )
    flux = flux_defaults["flux_version"]
    tools_doc: dict = as_object(yaml_fast.safe_load(TOOLS.read_text()), "package.yml")
    tools = tools_doc["tools"]
    assert {arch: pin["version"] for arch, pin in tools["flux"].items()} == {
        "amd64": flux,
        "arm64": flux,
    }
