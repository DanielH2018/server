"""Reconcile's line arm, against stub `dpkg` and `dpkg-query`.

The arm edits a real file under the test root, so the assertions read the file. The upgrade
test stands for the arm's side of dpkg replacing a conffile; the container job has dpkg's side.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_lines_arm.py
"""

import pytest
from _reconcile_arms import base
from _reconcile_host import Node

SYSCTL = "/etc/sysctl.conf"
SWAPPY = {
    "path": SYSCTL,
    "line": "vm.swappiness=10",
    "regexp": r"^\s*vm\.swappiness\s*=",
}


@pytest.fixture
def node(tmp_path) -> Node:
    return base(Node(tmp_path))


def declare(node: Node, *edits: dict) -> None:
    node.manifest["reconcilers"] = ["lines"]
    node.manifest["lines"] = {"edits": list(edits)}


def write(node: Node, path: str, text: str, mode: int | None = None) -> None:
    target = node.root / path.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    if mode is not None:
        target.chmod(mode)


def read(node: Node, path: str) -> str:
    return (node.root / path.lstrip("/")).read_text()


def own(node: Node, path: str, *, conffile: bool) -> None:
    node.state["owned"].append(path)
    node.state["conffiles"] = {"some-package": [path] if conffile else []}


# The line form.


def test_a_missing_file_is_created_with_the_declared_mode(node):
    write(node, "/etc/default/.keep", "")
    declare(node, {**SWAPPY, "path": "/etc/default/new.conf", "mode": "0640"})

    result = node.run()

    assert result.returncode == 0, result.stderr
    assert read(node, "/etc/default/new.conf") == "vm.swappiness=10\n"
    assert (node.root / "etc/default/new.conf").stat().st_mode & 0o777 == 0o640


def test_the_last_line_the_regexp_matches_is_replaced_in_place(node):
    write(node, SYSCTL, "a=1\nvm.swappiness = 60\nb=2\nvm.swappiness=30\nc=3\n")
    declare(node, SWAPPY)

    assert node.run().returncode == 0
    assert read(node, SYSCTL) == "a=1\nvm.swappiness = 60\nb=2\nvm.swappiness=10\nc=3\n"


# The conffile rule.


def test_every_missing_edit_of_one_file_applies(node):
    edits = [
        {"path": SYSCTL, "line": f"{key}=1", "regexp": rf"^{key}="}
        for key in ("a", "b", "c")
    ]
    write(node, SYSCTL, "")
    own(node, SYSCTL, conffile=True)
    declare(node, *edits)

    assert node.run().returncode == 0
    assert read(node, SYSCTL) == "a=1\nb=1\nc=1\n"


def test_a_dpkg_that_cannot_answer_refuses_the_edit(node):
    write(node, SYSCTL, "keep=1\n")
    node.state["fail"].append("dpkg -S")
    declare(node, SWAPPY)

    result = node.run()

    assert result.returncode == 1
    assert f"dpkg -S cannot say which package owns {SYSCTL}; refusing" in result.stderr
    assert read(node, SYSCTL) == "keep=1\n"


def test_an_owned_path_that_is_not_a_conffile_is_refused_and_fails_the_run(node):
    write(node, "/etc/demo/app.conf", "keep=1\n")
    own(node, "/etc/demo/app.conf", conffile=False)
    declare(node, {**SWAPPY, "path": "/etc/demo/app.conf"})

    result = node.run()

    assert result.returncode == 1
    assert "does not list it as a conffile" in result.stderr
    assert read(node, "/etc/demo/app.conf") == "keep=1\n"
    assert node.applied()["result"]["ok"] is False


def test_a_missing_package_owned_conffile_is_refused_and_not_created(node):
    # fact: hosts/components/aide-scan/CLAUDE.md#Autonomous-role contract (the scan runs weekly with no human in the loop)
    write(node, "/etc/.keep", "")
    own(node, "/etc/login.defs", conffile=True)
    declare(node, {**SWAPPY, "path": "/etc/login.defs"})

    result = node.run()

    assert result.returncode == 1
    assert "/etc/login.defs is missing and owned by some-package" in result.stderr
    assert "--force-confmiss some-package" in result.stderr
    assert not (node.root / "etc/login.defs").exists()


def test_an_upgrade_that_keeps_the_local_conffile_keeps_the_line_and_one_that_restored_the_packages_copy_gets_it_back(
    node,
):
    write(node, SYSCTL, "a=1\n")
    own(node, SYSCTL, conffile=True)
    declare(node, SWAPPY)
    assert node.run().returncode == 0

    assert node.run().returncode == 0, (
        "the local file was kept: the line is still there"
    )
    assert read(node, SYSCTL).count("vm.swappiness=10") == 1
    write(node, SYSCTL, "a=1\n")  # the upgrade restored the package's own copy

    assert node.run().returncode == 0
    assert read(node, SYSCTL) == "a=1\nvm.swappiness=10\n"


# Owner and mode survive a rewrite.


def test_rewriting_a_file_keeps_its_mode(node):
    write(node, "/home/pi/authorized_keys", "ssh-ed25519 AAA old\n", mode=0o640)
    declare(
        node,
        {
            "path": "/home/pi/authorized_keys",
            "line": "ssh-ed25519 AAA new nightly-pull",
            "regexp": "nightly-pull",
        },
    )

    assert node.run().returncode == 0
    target = node.root / "home/pi/authorized_keys"
    assert target.stat().st_mode & 0o7777 == 0o640
    assert "new nightly-pull" in target.read_text()


# A key file holding a forced-command key beside the operator's own.

KEY_FILE = "/home/ubuntu/.ssh/authorized_" + "keys"
OPERATOR = "ssh-ed25519 AAAAoperator ubuntu@laptop\n"
FORCED = 'restrict,command="/usr/local/bin/pull-shell /d/" ssh-ed25519'
OLD_KEY = f"{FORCED} AAAAold nightly-pull"
NEW_KEY = f"{FORCED} AAAAnew nightly-pull"
KEY_EDIT = {
    "path": KEY_FILE,
    "line": NEW_KEY,
    "regexp": "nightly-pull",
    "mode": "0600",
}


def test_a_rotated_key_replaces_the_line_anchored_on_its_comment_and_keeps_the_operators(
    node,
):
    write(node, KEY_FILE, f"{OPERATOR}{OLD_KEY}\n", 0o600)
    declare(node, KEY_EDIT)

    assert node.run().returncode == 0
    assert read(node, KEY_FILE) == f"{OPERATOR}{NEW_KEY}\n"


def test_a_missing_key_file_is_created_0600_under_a_0700_ssh_directory(node):
    write(node, "/home/ubuntu/.keep", "")
    declare(node, KEY_EDIT)

    assert node.run().returncode == 0
    assert read(node, KEY_FILE) == f"{NEW_KEY}\n"
    key_file = node.root / KEY_FILE.lstrip("/")
    ssh, home = key_file.parent, key_file.parent.parent
    assert ssh.stat().st_mode & 0o7777 == 0o700
    assert key_file.stat().st_mode & 0o7777 == 0o600
    # Both belong to the home's owner, the Pi user, and not to the root reconcile runs as.
    assert (ssh.stat().st_uid, key_file.stat().st_uid) == (home.stat().st_uid,) * 2


# Order: the edit comes before the activation that reads it, and before ufw.


def test_the_activation_reads_the_file_the_arm_just_edited(node):
    # `vm.swappiness 10` is not a sysctl line, so the activation's parse refuses it, but only if the
    # arm ran first.
    write(node, SYSCTL, "a=1\n")
    node.manifest["activations"] = {SYSCTL: "sysctl"}
    declare(node, {**SWAPPY, "line": "vm.swappiness 10", "regexp": "vm.swappiness"})

    result = node.run()

    assert result.returncode == 1
    assert "unparsable line" in result.stderr and "vm.swappiness 10" in result.stderr
    assert node.calls("sysctl") == []
