"""daniel-server's Claude subjects ship in its host package.

These tests hold the packaged unit names each unit points at, the units the package leaves
disabled, and the sudoers grant it installs.

Run: uv run pytest hosts/lib/tests/host_baselines/test_claude_code_component.py
"""

import json
import shutil
import subprocess

import pytest

from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-server")


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


def text(package, path: str) -> str:
    return package.files[path][0].decode()


def test_the_remote_control_host_ships_disabled_and_restarts_only_by_hand(
    package, manifest
):
    assert f"{UNITS}/homelab-claude-rc.service" in package.files
    assert "homelab-claude-rc.service" not in manifest["enable_links"]
    assert "homelab-claude-rc-restart.timer" not in manifest["enable_links"]
    assert manifest["units"]["homelab-claude-rc.service"] == {"policy": "manual"}
    assert {
        "homelab-claude-agent.service",
        "homelab-claude-cgroup-metrics.timer",
        "homelab-claude-clone-sync.timer",
        "homelab-claude-dotfiles-sync.timer",
        "homelab-rootq.socket",
    } <= set(manifest["enable_links"])


def test_each_packaged_unit_names_its_packaged_sibling(package):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)
    rc = text(package, f"{UNITS}/homelab-claude-rc.service")
    assert "\nOnFailure=homelab-claude-rc-alert.service\n" in rc
    restart = text(package, f"{UNITS}/homelab-claude-rc-restart.service")
    assert "try-restart homelab-claude-rc.service\n" in restart
    timer = text(package, f"{UNITS}/homelab-claude-cgroup-metrics.timer")
    assert "\nUnit=homelab-claude-cgroup-metrics.service\n" in timer
    for sync in ("clone-sync", "dotfiles-sync"):
        unit = text(package, f"{UNITS}/homelab-claude-{sync}.service")
        assert "\nOnFailure=homelab-retry@%n.service\n" in unit
        # Observability's host-checks rules read the textfile by its Ansible-era name.
        assert f"write_check_textfile claude-{sync} 1 " in unit


def test_the_agents_worktree_sweep_runs_the_packaged_script_in_its_home_without_the_ping_key(
    package, manifest
):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-worktree-sweep`, the agent's merged worktrees)
    unit = text(package, f"{UNITS}/homelab-claude-worktree-sweep.service")
    assert "\nUser=claude\n" in unit
    assert "\nEnvironment=HOME=/var/lib/claude\n" in unit
    assert "\nExecStart=/usr/lib/homelab/worktree-sweep\n" in unit
    assert "/usr/lib/homelab/worktree-sweep" in package.files
    assert "\nImportCredential=" not in unit
    assert "\nLoadCredential=" not in unit
    assert "\nOnFailure=homelab-alert@%n.service\n" in unit
    assert "write_check_textfile claude-worktree-sweep 1 " in unit
    assert "homelab-claude-worktree-sweep.timer" in manifest["enable_links"]


VISUDO = shutil.which("visudo") or "/usr/sbin/visudo"


def visudo_check(tmp_path, grant: bytes) -> subprocess.CompletedProcess:
    path = tmp_path / "grant"
    path.write_bytes(grant)
    path.chmod(0o440)
    return subprocess.run(
        [VISUDO, "-cf", str(path)], capture_output=True, text=True, timeout=60
    )


def test_the_packaged_sudoers_grant_parses(package, tmp_path):
    # dpkg validates nothing, and a grant sudo cannot parse breaks sudo on the host.
    grant = package.files["/etc/sudoers.d/homelab-rootq"][0]
    result = visudo_check(tmp_path, grant)
    assert result.returncode == 0, result.stdout + result.stderr
