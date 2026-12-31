"""What the read-only root inspector ships and defaults to.

Run: uv run pytest hosts/components/claude-code/tests/test_rootq_install.py
"""

import hashlib

import pytest
from _setup_render import CLAUDE_CODE, render_component_text
from lib.git_testing import init_repo, scrubbed_env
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
