"""Runs of `claude-agent-setup` over a temporary home, with links and wrong inputs planted in it.

The render and its stubs come from `test_claude_agent_home.py`'s `rendered` fixture. Root must
not write through a link the agent planted, so each run checks a decoy beside the home stays
as it was.

Run: uv run pytest hosts/lib/tests/host_baselines/test_claude_agent_setup.py
"""

import getpass
import grp
import os
import shutil
import stat
import subprocess

import pytest
from test_claude_agent_home import mode, rendered

UI_LOGIN = "/run/homelab-secrets/claude-agent/homelab-ui-credentials.json"
GH_LOGIN = "/run/homelab-secrets/var/lib/claude/.config/gh/hosts.yml"
KUBECONFIG = (
    "users:\n  - name: homelab-readonly\n    user:\n      token: readonly-token\n"
)

__all__ = ["rendered"]

LOGIN_KEY = 'from="10.0.0.215",restrict ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 ubuntu\n'


@pytest.fixture
def agent_home(rendered):
    """A fresh home holding only what the users arm leaves, a decoy beside it, and the inputs."""
    _, _, paths = rendered
    try:
        grp.getgrnam(getpass.getuser())
    except KeyError:
        pytest.skip(
            "the setup script names the operator's group by the operator's name"
        )
    root = paths["home"].parent
    decoy = root / "decoy"
    for path in (paths["home"], paths["templates"], paths["operator_home"], decoy):
        shutil.rmtree(path, ignore_errors=True)
    paths["templates"].mkdir()
    for name in (
        "profile",
        "gitconfig",
        "CLAUDE.md",
        "chezmoi-seed.toml",
        "ssh-config",
    ):
        (paths["templates"] / name).write_text(f"{name}\n")
    (paths["templates"] / "authorized_keys").write_text(LOGIN_KEY)
    (paths["operator_home"] / ".kube").mkdir(parents=True)
    (paths["operator_home"] / ".kube" / "config").write_text(KUBECONFIG)
    shutil.rmtree(paths["dryrun_token"].parent, ignore_errors=True)
    paths["dryrun_token"].parent.mkdir()
    paths["dryrun_token"].write_text("dryrun-token\n")
    # The clone and the dotfiles source exist, so the script reaches for no network.
    (paths["home"] / "server" / ".git").mkdir(parents=True)
    (paths["home"] / ".local" / "share" / "chezmoi" / ".git").mkdir(parents=True)
    decoy.mkdir(mode=0o700)
    (decoy / "keep").write_text("keep\n")
    return {**paths, "decoy": decoy}


def run_setup(rendered) -> subprocess.CompletedProcess:
    _, stubs, paths = rendered
    env = {"PATH": f"{stubs}:/usr/local/bin:/usr/bin:/bin"}
    return subprocess.run(
        ["bash", str(paths["setup"])],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def untouched(decoy) -> bool:
    return (
        stat.S_IMODE(decoy.stat().st_mode) == 0o700
        and sorted(entry.name for entry in decoy.iterdir()) == ["keep"]
        and (decoy / "keep").read_text() == "keep\n"
    )


def test_the_setup_gives_each_path_its_mode_and_a_second_run_changes_nothing(
    rendered, agent_home
):
    home = agent_home["home"]
    for _ in range(2):
        result = run_setup(rendered)
        assert result.returncode == 0, result.stderr
    modes = {
        ".": 0o750,
        ".ssh": 0o750,
        ".local/bin": 0o755,
        ".config/homelab-ui": 0o710,
        ".claude/artifacts": 0o750,
        ".profile": 0o644,
        ".config/chezmoi/chezmoi.toml": 0o600,
        ".kube/config": 0o600,
        ".kube/dryrun-config": 0o600,
    }
    assert {name: mode(home / name) for name in modes} == modes
    # The home and the shared directories are setgid, so the operator's group reaches new files.
    for name in (".", ".claude/artifacts"):
        assert (home / name).stat().st_mode & stat.S_ISGID
    assert (home / ".kube" / "config").read_text() == KUBECONFIG
    assert (home / ".kube" / "dryrun-config").read_text() == KUBECONFIG.replace(
        "readonly-token", "dryrun-token"
    )
    # The logins render under /run, outside the home; the agent reaches them through these links.
    assert os.readlink(home / ".config/homelab-ui/credentials.json") == UI_LOGIN
    assert os.readlink(home / ".config/gh/hosts.yml") == GH_LOGIN
    assert (home / ".profile").read_text() == "profile\n"


def test_a_second_run_leaves_a_file_that_already_matches_in_place(rendered, agent_home):
    profile = agent_home["home"] / ".profile"
    assert run_setup(rendered).returncode == 0
    before = profile.stat().st_ctime_ns
    assert run_setup(rendered).returncode == 0
    assert profile.stat().st_ctime_ns == before


@pytest.mark.parametrize("drift", ["content", "mode"])
def test_a_file_whose_content_or_mode_drifted_is_rewritten(rendered, agent_home, drift):
    profile = agent_home["home"] / ".profile"
    assert run_setup(rendered).returncode == 0
    if drift == "content":
        (agent_home["templates"] / "profile").write_text("profile v2\n")
    else:
        profile.chmod(0o600)
    assert run_setup(rendered).returncode == 0
    assert mode(profile) == 0o644
    assert profile.read_text() == (
        "profile v2\n" if drift == "content" else "profile\n"
    )


def plant_link(home, relative, decoy):
    (home / relative).parent.mkdir(parents=True, exist_ok=True)
    os.symlink(decoy, home / relative)


@pytest.mark.parametrize(
    "relative", [".ssh", ".config", ".config/homelab-ui", ".claude/artifacts"]
)
def test_a_link_where_a_directory_belongs_fails_the_run_and_leaves_its_target(
    rendered, agent_home, relative
):
    plant_link(agent_home["home"], relative, agent_home["decoy"])
    result = run_setup(rendered)
    assert result.returncode != 0
    assert "link" in result.stderr
    assert untouched(agent_home["decoy"])


def test_a_fifo_where_a_directory_belongs_fails_the_run_instead_of_blocking(
    rendered, agent_home
):
    fifo = agent_home["home"] / ".config" / "homelab-ui"
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    assert run_setup(rendered).returncode != 0


def test_a_link_at_a_file_the_setup_writes_is_replaced_and_its_target_left_alone(
    rendered, agent_home
):
    target = agent_home["decoy"] / "target"
    target.write_text("keep\n")
    os.symlink(target, agent_home["home"] / ".profile")
    result = run_setup(rendered)
    assert result.returncode == 0, result.stderr
    assert target.read_text() == "keep\n"
    assert not (agent_home["home"] / ".profile").is_symlink()
    assert (agent_home["home"] / ".profile").read_text() == "profile\n"


def test_a_link_at_the_login_keys_is_replaced_and_its_target_left_alone(
    rendered, agent_home
):
    login = agent_home["home"] / ".ssh" / "authorized_keys"
    login.parent.mkdir()
    os.symlink(agent_home["decoy"] / "keep", login)
    result = run_setup(rendered)
    assert result.returncode == 0, result.stderr
    assert not login.is_symlink() and login.read_text() == LOGIN_KEY
    assert untouched(agent_home["decoy"])


@pytest.mark.parametrize(
    "keys",
    [
        "",
        LOGIN_KEY + "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 unpinned\n",
        LOGIN_KEY + 'from="10.0.0.215",restrict \n',
    ],
    ids=["no line", "an unpinned key", "a blank key"],
)
def test_the_setup_refuses_login_keys_that_are_not_all_pinned_and_restricted(
    rendered, agent_home, keys
):
    (agent_home["templates"] / "authorized_keys").write_text(keys)
    result = run_setup(rendered)
    assert result.returncode != 0
    assert "authorized_keys holds a line" in result.stderr
    assert not (agent_home["home"] / ".ssh" / "authorized_keys").exists()


def test_a_link_to_a_login_replaces_a_file_or_a_link_and_leaves_the_old_target_alone(
    rendered, agent_home
):
    config = agent_home["home"] / ".config"
    (config / "homelab-ui").mkdir(parents=True)
    (config / "gh").mkdir()
    # A file left by an earlier writer, and a link the agent aimed elsewhere.
    (config / "homelab-ui" / "credentials.json").write_text("old\n")
    os.symlink(agent_home["decoy"] / "keep", config / "gh" / "hosts.yml")
    result = run_setup(rendered)
    assert result.returncode == 0, result.stderr
    assert os.readlink(config / "homelab-ui" / "credentials.json") == UI_LOGIN
    assert os.readlink(config / "gh" / "hosts.yml") == GH_LOGIN
    assert untouched(agent_home["decoy"])


def test_a_directory_where_a_login_link_belongs_fails_the_run(rendered, agent_home):
    (agent_home["home"] / ".config" / "homelab-ui" / "credentials.json").mkdir(
        parents=True
    )
    assert run_setup(rendered).returncode != 0


@pytest.mark.parametrize("tokens", [0, 2])
def test_a_kubeconfig_without_one_token_line_fails_the_run_and_writes_no_dryrun_config(
    rendered, agent_home, tokens
):
    config = agent_home["operator_home"] / ".kube" / "config"
    config.write_text("users:\n" + "      token: readonly-token\n" * tokens)
    result = run_setup(rendered)
    assert result.returncode != 0
    assert f"holds {tokens} token lines" in result.stderr
    assert not (agent_home["home"] / ".kube" / "dryrun-config").exists()


def test_a_token_no_longer_rendered_removes_the_dryrun_config_it_wrote(
    rendered, agent_home
):
    dryrun = agent_home["home"] / ".kube" / "dryrun-config"
    assert run_setup(rendered).returncode == 0
    assert dryrun.is_file()
    agent_home["dryrun_token"].unlink()
    result = run_setup(rendered)
    assert result.returncode == 0, result.stderr
    assert not dryrun.exists()
