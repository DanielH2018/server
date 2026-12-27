"""What the read-only root inspector ships and defaults to.

Run: uv run pytest hosts/components/claude-code/tests/test_rootq_install.py
"""

import hashlib

import homelab_rootq_socket
import pytest
import rootq_socket
from _setup_render import CLAUDE_CODE, render_component_text
from lib import yaml_fast
from lib.git_testing import init_repo, scrubbed_env
from lib.json_types import as_object
from lib.proc_testing import run as run_proc
from lib.proc_testing import write_exec

ROLE = CLAUDE_CODE
SCRIPT = "/usr/local/sbin/homelab-rootq"


def render_sudoers(users: list[str]) -> str:
    return render_component_text(
        "claude-code", "claude-rootq.sudoers.j2", {"claude_code_rootq_users": users}
    )


def test_the_sudoers_template_grants_one_command_per_user() -> None:
    rendered = render_sudoers(["ubuntu", "claude"])
    lines = [x for x in rendered.splitlines() if x and not x.startswith("#")]
    assert lines == [
        f"ubuntu ALL=(root) NOPASSWD: {SCRIPT}",
        f"claude ALL=(root) NOPASSWD: {SCRIPT}",
    ]


@pytest.fixture
def shim(tmp_path):
    """The shim run inside a scratch checkout, with sudo replaced by a recorder of its argv."""
    repo = init_repo(tmp_path / "repo")
    (repo / "conf").mkdir()
    (repo / "conf" / "a.yaml").write_text("network:\n  version: 2\n")
    (repo / "out.yaml").symlink_to("/etc/hostname")
    log = tmp_path / "sudo.argv"
    sudo = write_exec(tmp_path / "sudo", f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')

    def run(*args: str):
        result = run_proc(
            ["sh", str(ROLE / "files" / "rootq.sh"), *args],
            cwd=repo,
            env=scrubbed_env(HOMELAB_ROOTQ_SUDO=str(sudo)),
        )
        return result, log.read_text().splitlines() if log.exists() else None

    return run


def test_matches_hands_root_only_the_hash_of_the_repo_file(shim) -> None:
    result, argv = shim("matches", "/etc/netplan/a.yaml", "conf/a.yaml")
    assert result.returncode == 0, result.stderr
    digest = hashlib.sha256(b"network:\n  version: 2\n").hexdigest()
    assert argv == ["-n", SCRIPT, "matches", "/etc/netplan/a.yaml", digest]


def test_every_other_verb_passes_its_arguments_through_unchanged(shim) -> None:
    _, argv = shim("cat", "/etc/netplan/a.yaml")
    assert argv == ["-n", SCRIPT, "cat", "/etc/netplan/a.yaml"]


def directives(template: str) -> dict[str, str]:
    """`Key=Value` for every directive line of a rendered unit. A repeated key keeps its last."""
    found = {}
    for line in render_component_text("claude-code", template).splitlines():
        if "=" in line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            found[key.strip()] = value.strip()
    return found


def defaults() -> dict:
    return as_object(
        yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text()),
        "defaults/main.yml",
    )


def test_the_socket_admits_only_its_group_and_runs_the_installed_helper() -> None:
    socket = directives("homelab-rootq.socket.j2")
    service = directives("homelab-rootq@.service.j2")
    d = defaults()
    assert socket["ListenStream"] == d["claude_code_rootq_socket_path"]
    assert socket["ListenStream"] == rootq_socket.SOCKET
    assert (socket["Accept"], socket["SocketUser"], socket["SocketMode"]) == (
        "yes",
        "root",
        "0660",
    )
    assert socket["SocketGroup"] == d["claude_code_rootq_socket_group"]
    assert service["ExecStart"] == d["claude_code_rootq_socket_helper"]
    assert service["StandardInput"] == "socket"
    # Only the helper's own sendall may reach the socket; a traceback goes to the journal.
    assert (service["StandardOutput"], service["StandardError"]) == (
        "journal",
        "journal",
    )
    assert service["NoNewPrivileges"] == "yes"
    assert int(service["RuntimeMaxSec"]) > homelab_rootq_socket.RUN_TIMEOUT_S


def test_the_service_keeps_the_hosts_network_namespace_for_nft_and_ufw() -> None:
    """A private namespace would make `nft list ruleset` print an empty ruleset, not refuse."""
    service = directives("homelab-rootq@.service.j2")
    assert not {
        "PrivateNetwork",
        "RestrictAddressFamilies",
        "CapabilityBoundingSet",
    } & set(service)


def test_the_helper_runs_the_script_the_sudo_grant_names() -> None:
    assert homelab_rootq_socket.SCRIPT == SCRIPT
    assert defaults()["claude_code_rootq_script"] == SCRIPT
