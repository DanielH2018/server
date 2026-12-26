"""The agent's home, written by `claude-agent-home` and `claude-agent-setup` in a temporary home.

hosts/components/claude-code ships `claude-agent-setup`, which runs as root, and the
`claude-agent-home` it calls. Each test renders daniel-box's package with the agent's home, keys
and memory stores moved under a temporary root and the agent and operator set to the user running
the test, then runs the script with a `runuser` stub that drops its user argument. ssh-keygen, sed,
cp, install and chown are the real ones.

The agent owns its home and can replace a path there with a link at any moment, so root must not
act on such a path by name. The tests here scan the rendered text for a root command aimed at a
path in the home; `test_claude_agent_setup.py` runs the setup script over planted links.

Run: uv run pytest hosts/lib/tests/host_baselines/test_claude_agent_home.py
"""

import getpass
import re
import shutil
import subprocess

import pytest
import yaml

from lib.estate import Inventory
from lib.inventory_lists import host_vars_file
from lib.proc_testing import fake_bin, write_exec
from lib.render_guard import copy_host_files
from renderer.renderer_lib import host as host_mode

SCRIPT = "/usr/lib/homelab/claude-agent-home"
SETUP = "/usr/lib/homelab/claude-agent-setup"
# The operator's checkout prefix, with a `.` a regex would read as any character.
STRIP = "/home/op.x/server/"
DRYRUN_TOKEN = "/run/homelab-secrets/claude-agent/dryrun-token"
RUNUSER = '#!/bin/sh\n[ "$1" = -u ] && shift 2\n[ "$1" = -- ] && shift\nexec "$@"\n'


def render_host(root, paths, claude_code_user: str):
    """daniel-box's package with the agent's paths under root, and sessions run as claude_code_user."""
    host_vars = copy_host_files(root / "hosts")
    path = host_vars_file("daniel-box", host_vars)
    overrides = {
        "claude_code_agent_user": getpass.getuser(),
        "claude_code_user": claude_code_user,
        "sys_user": getpass.getuser(),
        "claude_code_agent_user_home": str(paths["home"]),
        "claude_code_agent_signing_key": str(paths["signing"]),
        "claude_agent_ssh_key_path": str(paths["peer"]),
        "claude_code_agent_memory_dir": str(paths["agent_memory"]),
        "claude_code_operator_memory_dir": str(paths["operator_memory"]),
        "claude_code_agent_memory_seed_strip": STRIP,
        "claude_code_agent_memory_seed_stale": str(paths["stale"]),
    }
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), **overrides}))
    return host_mode.render_host("daniel-box", inventory=Inventory(host_vars=host_vars))


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """The script and the paths it renders for, shared by every test in the module."""
    root = tmp_path_factory.mktemp("render").resolve()
    home = root / "home"
    paths = {
        "home": home,
        "templates": root / "templates",
        "operator_home": root / "operator-home",
        "signing": home / ".ssh" / "git_signing_ed25519",
        "peer": home / ".ssh" / "peers_ed25519",
        "agent_memory": home / ".claude" / "projects" / "-srv-clone" / "memory",
        "operator_memory": root / "operator" / "memory",
        "stale": root / "state" / "claude-agent-memory-stale",
        "dryrun_token": root / "secrets" / "dryrun-token",
    }
    package = render_host(root, paths, getpass.getuser())
    script = write_exec(root / "claude-agent-home", package.files[SCRIPT][0].decode())
    paths["raw"] = {name: package.files[name][0].decode() for name in (SETUP, SCRIPT)}
    # The packaged chezmoi exists only on a host, so the script copies a stand-in from the root.
    chezmoi = write_exec(root / "packaged-chezmoi", "exit 0\n")
    # The setup script's fixed paths move under the temporary root.
    paths["setup_text"] = (
        paths["raw"][SETUP]
        .replace(
            "templates=/usr/lib/homelab/claude-agent", f"templates={paths['templates']}"
        )
        .replace("/usr/lib/homelab/bin/chezmoi", str(chezmoi))
        .replace(SCRIPT, str(script))
        .replace("/home/$operator/", f"{paths['operator_home']}/")
        .replace(DRYRUN_TOKEN, str(paths["dryrun_token"]))
        # Only root can give a file to root.
        .replace("place root root ", 'place "$agent" "$operator" ')
    )
    paths["setup"] = root / "claude-agent-setup"
    paths["setup"].write_text(paths["setup_text"])
    no_ops = ("usermod", "groupadd", "getent", "loginctl", "setfacl")
    stubs = fake_bin(
        root / "stubs", runuser=RUNUSER, **dict.fromkeys(no_ops, "exit 0\n")
    )
    return script, stubs, paths


@pytest.fixture
def home(rendered):
    """A fresh home with the directories claude-agent-setup creates before it runs the script."""
    _, _, paths = rendered
    for path in (paths["home"], paths["operator_memory"].parent, paths["stale"].parent):
        shutil.rmtree(path, ignore_errors=True)
    for directory in (".ssh", ".config/git", ".local/bin"):
        (paths["home"] / directory).mkdir(parents=True)
    paths["agent_memory"].mkdir(parents=True)
    paths["operator_memory"].mkdir(parents=True)
    return paths


def run(rendered, check: bool = True) -> subprocess.CompletedProcess:
    script, stubs, _ = rendered
    env = {"PATH": f"{stubs}:/usr/local/bin:/usr/bin:/bin"}
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
    )
    assert not check or result.returncode == 0, result.stderr
    return result


def mode(path) -> int:
    return path.stat().st_mode & 0o777


def test_both_keys_are_generated_with_their_modes_and_signing_is_allowed(
    rendered, home
):
    run(rendered)
    for key in (home["signing"], home["peer"]):
        assert (mode(key), mode(key.with_suffix(".pub"))) == (0o600, 0o644)
    signers = (home["home"] / ".config" / "git" / "allowed_signers").read_text()
    public = home["signing"].with_suffix(".pub").read_text().strip()
    assert signers.endswith(f' namespaces="git" {public}\n')


def test_a_second_run_keeps_the_keys(rendered, home):
    run(rendered)
    first = home["peer"].read_bytes(), home["signing"].read_bytes()
    run(rendered)
    assert (home["peer"].read_bytes(), home["signing"].read_bytes()) == first


def test_the_seed_copies_the_store_and_strips_the_prefix_as_a_literal(rendered, home):
    # "/home/opXx/server/" matches STRIP only if its "." is read as a regex wildcard.
    (home["operator_memory"] / "MEMORY.md").write_text(
        f"- [a]({STRIP}docs/a.md)\n- [b](/home/opXx/server/b.md)\n"
    )
    (home["operator_memory"] / "note.md").write_text(f"see {STRIP}x.py\n")
    run(rendered)
    index = (home["agent_memory"] / "MEMORY.md").read_text()
    assert index == "- [a](docs/a.md)\n- [b](/home/opXx/server/b.md)\n"
    assert (home["agent_memory"] / "note.md").read_text() == "see x.py\n"
    assert mode(home["agent_memory"] / "note.md") == 0o640
    # The operator's store is only read.
    assert STRIP in (home["operator_memory"] / "note.md").read_text()


def test_a_run_as_the_agent_after_one_as_the_agent_keeps_what_it_wrote(rendered, home):
    (home["operator_memory"] / "MEMORY.md").write_text("the operator's\n")
    (home["agent_memory"] / "MEMORY.md").write_text("stale\n")
    home["stale"].parent.mkdir()
    home["stale"].touch()
    run(rendered)
    assert not home["stale"].exists()
    (home["agent_memory"] / "MEMORY.md").write_text("the agent's\n")
    run(rendered)
    assert (home["agent_memory"] / "MEMORY.md").read_text() == "the agent's\n"


def test_after_a_run_as_the_operator_the_seed_replaces_a_store_that_differs(
    rendered, home
):
    (home["operator_memory"] / "MEMORY.md").write_text(
        f"- [a]({STRIP}a.md)\n- [b](b.md)\n"
    )
    (home["operator_memory"] / "b.md").write_text("the operator's b\n")
    (home["agent_memory"] / "MEMORY.md").write_text("- [a](a.md)\n")
    (home["agent_memory"] / "only-the-agent.md").write_text("stale\n")
    home["stale"].parent.mkdir()
    home["stale"].touch()
    run(rendered)
    assert sorted(p.name for p in home["agent_memory"].iterdir()) == [
        "MEMORY.md",
        "b.md",
    ]
    assert (
        home["agent_memory"] / "MEMORY.md"
    ).read_text() == "- [a](a.md)\n- [b](b.md)\n"
    assert not home["stale"].exists()


def test_a_run_as_the_operator_marks_the_agents_store_stale_and_leaves_it(
    rendered, home
):
    _, stubs, paths = rendered
    package = render_host(paths["home"].parent, paths, "an-operator")
    script = write_exec(
        paths["home"].parent / "claude-agent-home-as-operator",
        package.files[SCRIPT][0].decode(),
    )
    (home["operator_memory"] / "MEMORY.md").write_text("the operator's\n")
    (home["agent_memory"] / "MEMORY.md").write_text("the agent's\n")
    env = {"PATH": f"{stubs}:/usr/local/bin:/usr/bin:/bin"}
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert home["stale"].exists()
    assert (home["agent_memory"] / "MEMORY.md").read_text() == "the agent's\n"


def test_a_copy_that_fails_partway_removes_the_index_so_the_next_run_retries(
    rendered, home
):
    (home["operator_memory"] / "MEMORY.md").write_text("the operator's\n")
    # The agent's cp copies everything, then fails.
    fake_bin(home["home"] / ".local" / "bin", cp='/bin/cp "$@"\nexit 1\n')
    result = run(rendered, check=False)
    assert result.returncode != 0
    assert "the next run copies again" in result.stderr
    assert not (home["agent_memory"] / "MEMORY.md").exists()


# Root runs both scripts and the agent owns every directory below its home: a root command naming
# such a path follows a link the agent planted.
ROOT_WRITES = {
    "chmod",
    "chown",
    "cp",
    "install",
    "ln",
    "mkdir",
    "mv",
    "rm",
    "rsync",
    "sed",
    "setfacl",
    "tee",
    "touch",
}
# Commands that take their destination last; the rest take every path after their first word.
DESTINATION_LAST = {"cp", "install", "ln", "mv", "rsync"}
OPTIONS_WITH_A_VALUE = {"-o", "-g", "-m", "--owner", "--group", "--mode"}
AGENT_PATH = re.compile(r"\$\{?(home|clone|key|peer_key|agent_memory|shared|[1-9])\b")
# A path reached through a directory the script opened and checked.
OPEN_HANDLE = '"$pinned'


def root_writes_by_name(text: str) -> list[str]:
    """The root commands whose target is a path in the agent's home, reached by its name."""
    found = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(("#", "{%")):
            continue
        for segment in re.split(r"&&|\|\||[|;]|(?:^|\s)[{}](?:\s|$)", line):
            words = segment.split()
            if not words or words[0] not in ROOT_WRITES:
                continue
            positional = [
                word
                for index, word in enumerate(words[1:])
                if not word.startswith("-")
                and (index == 0 or words[index] not in OPTIONS_WITH_A_VALUE)
            ]
            if words[0] in DESTINATION_LAST:
                targets = words[-1:]
            elif words[0] in {"chmod", "chown", "sed"}:
                targets = positional[1:]
            else:
                targets = positional
            found += [
                f"{line}  <- {target}"
                for target in targets
                if AGENT_PATH.search(target) and not target.startswith(OPEN_HANDLE)
            ]
    return found


# Lines the setup and home scripts held before root stopped naming the agent's paths.
NAMED_PATH_LINES = [
    'ln -sfn "$ui_login" "$home/.config/homelab-ui/credentials.json"',
    'dir() { install -d -o "$agent" -g "$operator" -m "$1" "$2"; }',
    'put() { install -o "$agent" -g "$operator" -m "$1" "$templates/$2" "$home/$3"; }',
    'chown "$agent:$operator" "$key" "$key.pub"',
    'chmod 0600 "$key"',
    'rm -f "$home/.config/homelab-ui/credentials.json"',
    'setfacl --default --modify "group:$operator:rX" "$shared"',
    'install -o "$agent" -g "$operator" -m 0600 "/home/$operator/.kube/config" "$home/.kube/config"',
    'if ! { rsync -rLptog --chown="$agent:$operator" "$operator_memory/." "$agent_memory/" &&',
]
# Lines that are safe: the agent acts, or root acts on an open handle or on a path of its own.
SAFE_LINES = [
    'ln -sfnT "$1" "$pinned/${2##*/}"',
    'as_agent chmod 0600 "$1"',
    'install -T -o "$1" -g "$2" -m "$3" "$4" "$pinned/${5##*/}"',
    'chown "$agent:$operator" "$pinned"',
    'rm -rf "$staging"',
    'chown -R "$agent" "$staging"',
]


@pytest.mark.parametrize("line", NAMED_PATH_LINES)
def test_the_scan_flags_a_root_command_that_names_a_path_in_the_agents_home(line):
    assert root_writes_by_name(line)


@pytest.mark.parametrize("line", SAFE_LINES)
def test_the_scan_passes_the_agent_acting_and_root_on_a_handle_or_its_own_path(line):
    assert root_writes_by_name(line) == []


@pytest.mark.parametrize("script", [SETUP, SCRIPT])
def test_no_root_command_names_a_path_in_the_agents_home(rendered, script):
    _, _, paths = rendered
    assert root_writes_by_name(paths["raw"][script]) == []
