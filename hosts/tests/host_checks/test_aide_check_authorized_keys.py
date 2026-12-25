"""Guards on how the weekly AIDE check judges a change to an authorized_keys file.

No package owns these files, though the host package writes key lines into them: its lines arm,
and claude-agent-setup for the agent's file. A change is explained only when every line added or
removed is a whole line the package declares for that file, now or when the baseline advanced.
The case table below is the rule.

Run: uv run pytest hosts/tests/host_checks/test_aide_check_authorized_keys.py
"""

import json
from typing import Any, cast

import pytest
from lib import yaml_fast
from _aide_check_run import (
    ADDED,
    CHANGED_CONTENT,
    CLEAN_REPORT,
    SCRIPT,
    _report,
    _run_check,
)
from _aide_fake_host import HOST_MANIFEST
from _helpers import REPO
from _shell_render import render_shell_script

KEYS = "/home/ubuntu/.ssh/authorized_keys"
OTHER_KEYS = "/home/other/.ssh/authorized_keys"
OPERATOR = "ssh-ed25519 AAAAoperator operator@laptop\n"
MACHINE = 'from="10.0.0.2" ssh-ed25519 AAAAmachine box-machine'
UNPINNED = "ssh-ed25519 AAAAmachine box-machine"
OTHERS = 'from="10.0.0.3" ssh-ed25519 AAAAothers other-machine'
AGENT_KEYS = "/var/lib/claude/.ssh/authorized_keys"
AGENT_SOURCE = "/usr/lib/homelab/claude-agent/authorized_keys"
PEER = 'from="10.0.0.2",restrict ssh-ed25519 AAAApeer peers'
OLD_PEER = "ssh-ed25519 AAAApeer peers"


def _manifest(line: str = MACHINE) -> str:
    edits = [{"path": KEYS, "line": line}, {"path": OTHER_KEYS, "line": OTHERS}]
    return json.dumps({"lines": {"edits": edits}})


def _setup(
    now: str, before: str | None = OPERATOR, path: str = KEYS, declared_before=MACHINE
) -> dict:
    """The file at `path` holding `now`, its accepted copy `before`, and both manifests."""
    accepted = {"manifest.json": _manifest(declared_before)}
    if before is not None:
        accepted[f"keys{path}"] = before
    return {"rewrite": {path: now, HOST_MANIFEST: _manifest()}, "accepted": accepted}


def _agent_setup(now: str) -> dict:
    """The agent's file holding `now`, installed from a source that declared OLD_PEER before."""
    setup = _setup(now, before=OLD_PEER + "\n", path=AGENT_KEYS)
    setup["rewrite"][AGENT_SOURCE] = PEER + "\n"
    setup["accepted"]["agent_keys"] = OLD_PEER + "\n"
    return setup


ACCEPTED = {
    "a declared key added": (KEYS, CHANGED_CONTENT, _setup(OPERATOR + MACHINE + "\n")),
    "a declared line rewritten from the form declared before": (
        KEYS,
        CHANGED_CONTENT,
        _setup(
            OPERATOR + MACHINE + "\n",
            before=OPERATOR + UNPINNED + "\n",
            declared_before=UNPINNED,
        ),
    ),
    "a new file holding only declared lines": (
        KEYS,
        ADDED,
        _setup(MACHINE + "\n", before=None),
    ),
    "the agent's file following the package's copy": (
        AGENT_KEYS,
        CHANGED_CONTENT,
        _agent_setup(PEER + "\n"),
    ),
}

UNDECLARED = "a line added or removed is not one the package declares for this file"
REJECTED = {
    "an undeclared key added beside a declared one": (
        KEYS,
        _setup(OPERATOR + MACHINE + "\nssh-ed25519 AAAAintruder x\n"),
        UNDECLARED,
    ),
    "a declared key in another user's file": (
        OTHER_KEYS,
        _setup(OPERATOR + MACHINE + "\n", path=OTHER_KEYS),
        UNDECLARED,
    ),
    "a declared key with other options": (
        KEYS,
        _setup(OPERATOR + MACHINE.replace("10.0.0.2", "0.0.0.0/0") + "\n"),
        UNDECLARED,
    ),
    "a key added to the agent's file beside the package's": (
        AGENT_KEYS,
        _agent_setup(PEER + "\nssh-ed25519 AAAAintruder x\n"),
        UNDECLARED,
    ),
    "no copy of the file from the accepted run": (
        KEYS,
        _setup(OPERATOR + MACHINE + "\n", before=None),
        "no copy of it from the run the baseline advanced to, so its change cannot be judged",
    ),
}


@pytest.mark.parametrize(
    ("path", "summary", "setup"), ACCEPTED.values(), ids=ACCEPTED.keys()
)
def test_a_key_change_the_package_declares_is_clean(tmp_path, path, summary, setup):
    _, pushed, _, _ = _run_check(tmp_path, _report(f"{summary}: {path}"), rc=4, **setup)
    assert pushed[0] == "up", pushed


@pytest.mark.parametrize(
    ("path", "setup", "reason"), REJECTED.values(), ids=REJECTED.keys()
)
def test_a_key_change_the_package_does_not_declare_is_flagged(
    tmp_path, path, setup, reason
):
    _, pushed, logged, _ = _run_check(
        tmp_path, _report(f"{CHANGED_CONTENT}: {path}"), rc=4, **setup
    )
    assert pushed[0] == "down", pushed
    assert f"unexplained: {path} ({reason})" in logged, logged


def test_an_advance_keeps_root_only_copies_of_the_key_files(tmp_path):
    rewrite = {KEYS: OPERATOR, AGENT_SOURCE: PEER + "\n"}
    _run_check(tmp_path, CLEAN_REPORT, rc=0, rewrite=rewrite)
    accounts = tmp_path / "aide-db" / "accounts"
    for copy, content in (
        (accounts / f"keys{KEYS}", OPERATOR),
        (accounts / "agent_keys", PEER + "\n"),
    ):
        assert copy.read_text() == content
        assert copy.stat().st_mode & 0o777 == 0o600


def test_the_agents_file_and_its_source_are_the_claude_code_components():
    component = REPO / "hosts" / "components" / "claude-code"
    defaults = cast(
        Any, yaml_fast.safe_load((component / "defaults" / "main.yml").read_text())
    )
    shipped = cast(Any, yaml_fast.safe_load((component / "component.yml").read_text()))
    body = render_shell_script(*SCRIPT)
    assert (
        f"AGENT_KEYS={defaults['claude_code_agent_user_home']}/.ssh/authorized_keys\n"
        in body
    )
    assert f"AGENT_KEYS_SOURCE={AGENT_SOURCE}\n" in body
    assert AGENT_SOURCE in [row["dst"] for row in shipped["files"]]
