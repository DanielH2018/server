"""The toolchain the triage and Renovate setups copy from the operator for their sessions."""

import re
from pathlib import Path

import _host_packages
import pytest

from lib.proc_testing import run, write_exec
from renderer.renderer_lib import host as host_mode

SETUPS = (
    "/usr/lib/homelab/claude-triage-setup",
    "/usr/lib/homelab/renovate-agent-setup",
)
GUARD = ".local/share/claude-guard/claude_guard"


@pytest.fixture(scope="module")
def box() -> host_mode.Package:
    return _host_packages.package("daniel-box")


@pytest.fixture
def operator(tmp_path: Path) -> Path:
    home = tmp_path / "operator"
    for folder in (f"{GUARD}/core", ".claude/hooks"):
        (home / folder).mkdir(parents=True)
    (home / GUARD / "decider").write_text("core\n")
    write_exec(home / GUARD / "core/shfmt", "#!/bin/sh\necho v3\n")
    return home


def copy_toolchain(
    box: host_mode.Package, setup: str, operator: Path
) -> tuple[int, str, Path]:
    """Runs the part of `setup` that copies the operator's files, as this user."""
    text = box.files[setup][0].decode()
    copying = re.search(
        r"^stage=.*?(?=^as_ctl env UV_PYTHON)", text, re.MULTILINE | re.DOTALL
    )
    assert copying, f"{setup} has no copying part"
    tools = operator.parent / "tools"
    prelude = (
        f'set -euo pipefail\nas_ctl() {{ "$@"; }}\noperator={operator}\ntools={tools}\n'
    )
    done = run(["bash", "-c", prelude + copying[0]], check=False)
    return done.returncode, done.stderr, tools


@pytest.mark.parametrize("setup", SETUPS)
def test_a_file_the_operator_deleted_leaves_the_copy(box, operator, setup):
    code, stderr, tools = copy_toolchain(box, setup, operator)
    assert code == 0, stderr
    assert (tools / GUARD / "decider").read_text() == "core\n"
    (operator / GUARD / "decider").unlink()
    code, stderr, tools = copy_toolchain(box, setup, operator)
    assert code == 0, stderr
    assert not (tools / GUARD / "decider").exists()
    assert (tools / GUARD / "core/shfmt").exists()


@pytest.mark.parametrize("setup", SETUPS)
@pytest.mark.parametrize("broken", ["missing", "failing"])
def test_a_guard_copy_without_a_working_shfmt_fails_the_setup(
    box, operator, setup, broken
):
    # fact: hosts/components/renovate-agent/CLAUDE.md#Arming it
    shfmt = operator / GUARD / "core/shfmt"
    if broken == "missing":
        shfmt.unlink()
    else:
        write_exec(shfmt, "#!/bin/sh\nexit 1\n")
    code, stderr, _ = copy_toolchain(box, setup, operator)
    assert code == 1
    assert "no working shfmt" in stderr


# A tree the controller owns, as each setup names it.
_CONTROLLERS = r'"?\$\{?(?:state|ctl_home|tools|clone)\}?/'
_ROOT_WRITE = re.compile(
    rf"^\s*(?:chown|chmod|chgrp|install|cp|mv|ln|touch|tee|rm|sed -i)\b.*{_CONTROLLERS}"
    rf"|>>?\s*{_CONTROLLERS}"
)


def root_writes(script: str) -> list[str]:
    """Each command root runs that writes to a path inside a tree the controller owns."""
    joined = script.replace("\\\n", " ")
    return [line for line in joined.splitlines() if _ROOT_WRITE.search(line)]


@pytest.mark.parametrize("setup", SETUPS)
def test_root_writes_nothing_inside_a_tree_the_controller_owns(box, setup):
    script = box.files[setup][0].decode()
    assert "as_ctl touch " in script
    assert root_writes(script) == []


@pytest.mark.parametrize(
    "line",
    [
        'exec 9>>"$state/run.lock"',
        'chown "$ctl:$ctl" "$ctl_home/run.lock"',
        'install -o "$ctl" -m 0640 "$old" \\\n  "$state/name"',
    ],
)
def test_a_root_write_inside_a_controllers_tree_is_flagged(line):
    assert root_writes(f"set -eu\n{line}\n") != []
