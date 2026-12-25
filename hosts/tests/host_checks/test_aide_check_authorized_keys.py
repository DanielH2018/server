"""Guards on how the weekly AIDE check judges a change to an authorized_keys file.

The host package's lines arm writes SSH key lines that no package owns, so the arm's own edits
paged. A change is explained only when every line added or removed is a whole line the package
declares for that file, now or when the baseline advanced. The case table below is the rule.

Run: uv run pytest hosts/tests/host_checks/test_aide_check_authorized_keys.py
"""

import json

import pytest
from _aide_check_run import (
    ADDED,
    CHANGED_CONTENT,
    CLEAN_REPORT,
    _report,
    _run_check,
)
from _aide_fake_host import HOST_MANIFEST

KEYS = "/home/ubuntu/.ssh/authorized_keys"
OTHER_KEYS = "/home/other/.ssh/authorized_keys"
OPERATOR = "ssh-ed25519 AAAAoperator operator@laptop\n"
MACHINE = 'from="10.0.0.2" ssh-ed25519 AAAAmachine box-machine'
UNPINNED = "ssh-ed25519 AAAAmachine box-machine"
OTHERS = 'from="10.0.0.3" ssh-ed25519 AAAAothers other-machine'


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


ACCEPTED = {
    "a declared key added": (CHANGED_CONTENT, _setup(OPERATOR + MACHINE + "\n")),
    "a declared line rewritten from the form declared before": (
        CHANGED_CONTENT,
        _setup(
            OPERATOR + MACHINE + "\n",
            before=OPERATOR + UNPINNED + "\n",
            declared_before=UNPINNED,
        ),
    ),
    "a new file holding only declared lines": (
        ADDED,
        _setup(MACHINE + "\n", before=None),
    ),
}

UNDECLARED = (
    "a line added or removed is not one the host package declares for this file"
)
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
    "no copy of the file from the accepted run": (
        KEYS,
        _setup(OPERATOR + MACHINE + "\n", before=None),
        "no copy of it from the run the baseline advanced to, so its change cannot be judged",
    ),
}


@pytest.mark.parametrize(("summary", "setup"), ACCEPTED.values(), ids=ACCEPTED.keys())
def test_a_key_change_the_lines_arm_declares_is_clean(tmp_path, summary, setup):
    _, pushed, _, _ = _run_check(tmp_path, _report(f"{summary}: {KEYS}"), rc=4, **setup)
    assert pushed[0] == "up", pushed


@pytest.mark.parametrize(
    ("path", "setup", "reason"), REJECTED.values(), ids=REJECTED.keys()
)
def test_a_key_change_the_lines_arm_does_not_declare_is_flagged(
    tmp_path, path, setup, reason
):
    _, pushed, logged, _ = _run_check(
        tmp_path, _report(f"{CHANGED_CONTENT}: {path}"), rc=4, **setup
    )
    assert pushed[0] == "down", pushed
    assert f"unexplained: {path} ({reason})" in logged, logged


def test_an_advance_keeps_root_only_copies_of_the_key_files(tmp_path):
    _run_check(tmp_path, CLEAN_REPORT, rc=0, rewrite={KEYS: OPERATOR})
    copy = tmp_path / "aide-db" / "accounts" / f"keys{KEYS}"
    assert copy.read_text() == OPERATOR
    assert copy.stat().st_mode & 0o777 == 0o600
