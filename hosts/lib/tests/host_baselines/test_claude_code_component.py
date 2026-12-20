"""daniel-server's Claude subjects ship in its host package, and the role ends there.

The component holds the templates, scripts and defaults the claude_code role installed, so
these tests hold what the package adds: the agent user and its live uid, the packaged unit
names each unit points at, and the units it leaves disabled.

Run: uv run pytest hosts/lib/tests/host_baselines/test_claude_code_component.py
"""

import json
import shutil
import subprocess

import pytest
import yaml

from lib.estate import Inventory
from lib.inventory_lists import host_vars_file
from lib.render_guard import copy_host_files
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused
from secrets_mgmt import host_secrets

COMPONENT = REPO / "hosts" / "components" / "claude-code"
# A role a component may name with `role:` that still ships a `files/` script.
UNITS = "/usr/lib/systemd/system"


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return host_mode.render_host("daniel-server")


@pytest.fixture(scope="module")
def manifest(package) -> dict:
    return json.loads(package.files["/usr/lib/homelab/manifest.json"][0])


def text(package, path: str) -> str:
    return package.files[path][0].decode()


def test_the_agent_user_is_declared_with_its_homelab_band_uid(package, manifest):
    assert manifest["users"]["users"] == [
        {
            "name": "claude",
            "uid": 900,
            "gid": 900,
            "home": "/var/lib/claude",
            "shell": "/bin/bash",
            "comment": "Claude agent",
        }
    ]
    assert text(package, "/usr/lib/sysusers.d/homelab.conf") == (
        'g claude 900\nu claude 900:900 "Claude agent" /var/lib/claude /bin/bash\n'
    )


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
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-clone-sync`, `claude-dotfiles-sync`)
    rc = text(package, f"{UNITS}/homelab-claude-rc.service")
    assert "\nOnFailure=homelab-claude-rc-alert.service\n" in rc
    restart = text(package, f"{UNITS}/homelab-claude-rc-restart.service")
    assert "try-restart homelab-claude-rc.service\n" in restart
    timer = text(package, f"{UNITS}/homelab-claude-cgroup-metrics.timer")
    assert "\nUnit=homelab-claude-cgroup-metrics.service\n" in timer
    for sync in ("clone-sync", "dotfiles-sync"):
        unit = text(package, f"{UNITS}/homelab-claude-{sync}.service")
        assert "\nOnFailure=homelab-alert@%n.service\n" in unit
        # Observability's host-checks rules read the textfile by its Ansible-era name.
        assert f"write_check_textfile claude-{sync} 1 " in unit


def test_the_agents_worktree_sweep_runs_the_packaged_script_in_its_home_without_the_ping_key(
    package, manifest
):
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-worktree-sweep`, the agent's merged worktrees)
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


def test_the_agents_github_token_is_a_host_secret_and_never_rendered(package):
    keys = host_secrets.tree_keys(REPO, "daniel-server")
    assert {"claude_code_agent_gh_token", "discord_alert_webhook"} <= keys
    template = text(
        package, "/usr/lib/homelab/secret-templates/var/lib/claude/.config/gh/hosts.yml"
    )
    assert "${claude_code_agent_gh_token}" in template


def render_with(tmp_path, component: dict, package: dict | None = None):
    """daniel-server rendered from a fixture `hosts/` tree holding only `component`.

    `package` goes into the host's package.yml beside its component list. The tree carries a
    copy of the real claude-code component, which a package may borrow from.
    """
    root = tmp_path / "hosts"
    (root / "lib").mkdir(parents=True)
    (root / "components" / "fixture").mkdir(parents=True, exist_ok=True)
    shutil.copytree(COMPONENT, root / "components" / "claude-code")
    (root / "components" / "fixture" / "component.yml").write_text(
        yaml.safe_dump(component)
    )
    (root / "daniel-server").mkdir()
    (root / "daniel-server" / "package.yml").write_text(
        yaml.safe_dump({"components": ["fixture"], **(package or {})})
    )
    return host_mode.render_host("daniel-server", root)


def test_a_component_renders_a_sibling_components_template_over_its_defaults(tmp_path):
    files = [
        {
            "src": "component:templates/login-slice-caps.conf.j2",
            "dst": "/usr/lib/systemd/system/user-995.slice.d/x.conf",
            "when": "claude_code_agent_user_enabled",
        }
    ]
    package = render_with(tmp_path, {"component": "claude-code", "files": files})
    text = package.files["/usr/lib/systemd/system/user-995.slice.d/x.conf"][0].decode()
    assert "MemoryHigh=" in text


def test_a_file_whose_when_is_false_is_left_out(tmp_path):
    files = [
        {
            "src": "component:files/rootq.sh",
            "dst": "/usr/lib/homelab/on",
            "when": "x_on",
        },
        {
            "src": "component:files/rootq.sh",
            "dst": "/usr/lib/homelab/off",
            "when": "not x_on",
        },
    ]
    package = render_with(
        tmp_path,
        {},
        {"component": "claude-code", "defaults": {"x_on": True}, "files": files},
    )
    assert "/usr/lib/homelab/on" in package.files
    assert "/usr/lib/homelab/off" not in package.files


def test_a_when_that_is_not_a_boolean_is_refused(tmp_path):
    files = [
        {
            "src": "component:files/rootq.sh",
            "dst": "/usr/lib/homelab/x",
            "when": "'false'",
        }
    ]
    with pytest.raises(RenderRefused, match="not a boolean"):
        render_with(tmp_path, {}, {"component": "claude-code", "files": files})


def test_a_package_renders_a_borrowed_components_template_over_its_defaults(tmp_path):
    files = [
        {
            "src": "component:templates/login-slice-caps.conf.j2",
            "dst": "/usr/lib/systemd/system/user-995.slice.d/x.conf",
            "when": "claude_code_agent_user_enabled",
        }
    ]
    package = render_with(tmp_path, {}, {"component": "claude-code", "files": files})
    text = package.files["/usr/lib/systemd/system/user-995.slice.d/x.conf"][0].decode()
    assert "MemoryHigh=" in text


def test_a_component_template_without_the_component_key_is_refused(tmp_path):
    files = [{"src": "component:templates/login-slice-caps.conf.j2", "dst": "/x"}]
    with pytest.raises(RenderRefused, match="names a component, and it lists none"):
        render_with(tmp_path, {}, {"files": files})


def test_a_component_outside_the_allowlist_is_refused(tmp_path):
    with pytest.raises(RenderRefused, match="component 'fixture' is not one of"):
        render_with(tmp_path, {}, {"component": "fixture", "files": []})


def test_a_borrowed_path_out_of_the_component_is_refused(tmp_path):
    files = [{"src": "component:../fixture/component.yml", "dst": "/x"}]
    with pytest.raises(RenderRefused, match="is outside the component"):
        render_with(tmp_path, {}, {"component": "claude-code", "files": files})


def test_a_components_own_defaults_file_sits_beneath_its_defaults(tmp_path):
    (tmp_path / "hosts" / "components" / "fixture" / "defaults").mkdir(parents=True)
    (
        tmp_path / "hosts" / "components" / "fixture" / "defaults" / "main.yml"
    ).write_text("x_own: true\nx_both: false\n")
    files = [
        {"src": "component.yml", "dst": "/x/own", "when": "x_own"},
        {"src": "component.yml", "dst": "/x/both", "when": "x_both"},
    ]
    package = render_with(tmp_path, {"defaults": {"x_both": True}, "files": files})
    assert {"/x/own", "/x/both"} <= set(package.files)


BG_RESUME = (
    f"{UNITS}/homelab-claude-bg-resume.service",
    "/usr/local/lib/claude-bg-resume/bg_session_resume.py",
)


def render_daniel_server_with(tmp_path, **overrides):
    """daniel-server rendered with `overrides` laid over its host_vars."""
    host_vars = copy_host_files(tmp_path / "hosts")
    path = host_vars_file("daniel-server", host_vars)
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), **overrides}))
    return host_mode.render_host(
        "daniel-server", inventory=Inventory(host_vars=host_vars)
    )


def test_the_background_resume_ships_with_its_policy_and_link(package, manifest):
    assert all(path in package.files for path in BG_RESUME)
    assert manifest["units"]["homelab-claude-bg-resume.service"] == {"policy": "manual"}
    assert "homelab-claude-bg-resume.service" in manifest["enable_links"]


AUTHORIZED_KEYS = "/usr/lib/homelab/claude-agent/authorized_keys"
SETUP = "/usr/lib/homelab/claude-agent-setup"
REMOVAL = 'drop "$home/.ssh/authorized_keys"'
INSTALL = 'place root root 0644 "$templates/authorized_keys"'
OLD_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLDOLD peers"
)
NEW_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEWNEW peers"
)


def test_the_peer_login_off_ships_no_key_and_the_setup_removes_the_old_one(tmp_path):
    package = render_daniel_server_with(
        tmp_path,
        claude_agent_ssh_login_enabled=False,
        claude_agent_peer_public_key=OLD_KEY,
    )
    assert AUTHORIZED_KEYS not in package.files
    setup = text(package, SETUP)
    assert REMOVAL in setup
    assert INSTALL not in setup
    # `usermod -G` sets the whole list, so leaving ssh-users out drops the membership.
    assert "ssh-users" not in setup


def test_a_rotated_peer_key_replaces_the_old_one_in_authorized_keys(tmp_path):
    package = render_daniel_server_with(
        tmp_path,
        claude_agent_ssh_login_enabled=True,
        claude_agent_peer_public_key=NEW_KEY,
    )
    # Pinned to the key host's address, so a copy of the key works from nowhere else.
    assert (
        package.files[AUTHORIZED_KEYS][0].decode()
        == f'from="10.0.0.215",restrict {NEW_KEY}\n'
    )
    setup = text(package, SETUP)
    assert INSTALL in setup
    assert REMOVAL not in setup
    assert "ssh-users" in setup


def test_a_blank_peer_key_ships_no_file_and_leaves_the_one_ansible_wrote(tmp_path):
    package = render_daniel_server_with(
        tmp_path, claude_agent_ssh_login_enabled=True, claude_agent_peer_public_key=""
    )
    assert AUTHORIZED_KEYS not in package.files
    assert REMOVAL not in text(package, SETUP)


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


def test_daniel_boxs_packaged_takeover_grant_parses(tmp_path):
    grant = host_mode.render_host("daniel-box").files[
        "/etc/sudoers.d/homelab-takeover-check"
    ][0]
    assert b"NOPASSWD: /usr/local/sbin/homelab-takeover-check" in grant
    result = visudo_check(tmp_path, grant)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_malformed_sudoers_grant_is_flagged(tmp_path):
    result = visudo_check(tmp_path, b"ubu ntu ALL=(root NOPASSWD: /x\n")
    assert result.returncode != 0
