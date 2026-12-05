"""The break-glass kit's pins and stamp, and the nightly check of the stamp the operator recorded.

`hosts/lib/tests/bootstrap/test_bootstrap_host_local_build.py` holds the script's side: it reads
the stamp `bootstrap_kit.stamp` writes.

Run: uv run pytest scripts/validate/tests/host_cases/test_validate_bootstrap_kit.py
"""

import shutil

import pytest
from lib import yaml_fast

from lib.exit_codes import FAILED, OK
from lib.json_types import as_object
from lib.repo_paths import REPO
from validate import bootstrap_kit
from validate.validate_lib.bootstrap_plan import SCRIPT, kit_pins
from validate.validate_lib.host_container import CaseFailed

SCRIPT_TEXT = SCRIPT.read_text()
TOOLS: dict = as_object(
    yaml_fast.safe_load(
        (REPO / "hosts/packages/homelab-tools/package.yml").read_text()
    ),
    "homelab-tools package.yml",
)
NFPM_VERSION = TOOLS["tools"]["nfpm"]["amd64"]["version"].removeprefix("v")
NFPM_ARCHIVE = f"nfpm_{NFPM_VERSION}_Linux_x86_64.tar.gz"


def _tree(tmp_path):
    """A checkout holding the four files a stamp reads."""
    tree = tmp_path / "tree"
    (tree / "hosts").mkdir(parents=True)
    (tree / "estate").mkdir()
    shutil.copyfile(SCRIPT, tree / SCRIPT.relative_to(REPO))
    tools = tree / bootstrap_kit.TOOLS_SPEC
    tools.parent.mkdir(parents=True)
    shutil.copyfile(REPO / bootstrap_kit.TOOLS_SPEC, tools)
    (tree / "estate/vars.yml").write_text('host_python_version: "3.15.2"\n')
    (tree / "uv.lock").write_text('[[package]]\nname = "pydantic-core"\n')
    return tree


def _recorded(tmp_path, tree):
    record = tmp_path / "bootstrap_kit.stamp"
    entries = bootstrap_kit.tree_stamp(tree)
    record.write_text(bootstrap_kit.stamp_text(entries, "0" * 40))
    return record


def test_the_stamp_holds_both_architectures_pins_and_the_checkout_s_lock(tmp_path):
    tree = _tree(tmp_path)
    script = SCRIPT_TEXT

    entries = bootstrap_kit.tree_stamp(tree)

    for arch in bootstrap_kit.ARCHES:
        for name, (_, sha256) in kit_pins(script, arch).items():
            assert entries[name] == sha256
    assert entries["host_python_version"] == "3.15.2"
    assert entries["k3s_version"] == bootstrap_kit.script_value(script, "K3S_VERSION")
    assert len(entries["uv.lock"]) == len(entries["homelab-tools"]) == 64


def test_the_check_is_green_on_a_recorded_stamp_that_matches_the_checkout(
    tmp_path, capsys
):
    tree = _tree(tmp_path)
    record = _recorded(tmp_path, tree)

    assert bootstrap_kit.main(["check"], record, tree) == OK
    assert "matches this checkout" in capsys.readouterr().out


def _move(tree, rel, old, new):
    path = tree / rel
    text = path.read_text()
    assert old in text, f"{rel} no longer holds {old!r}"
    path.write_text(text.replace(old, new, 1))


@pytest.mark.parametrize(
    ("rel", "old", "new", "key"),
    [
        (
            "uv.lock",
            'name = "pydantic-core"',
            'name = "pydantic-core"\nv = 2',
            "uv.lock",
        ),
        (
            bootstrap_kit.TOOLS_SPEC,
            "      version: ",
            "      version: 0",
            "homelab-tools",
        ),
    ],
    ids=["uv.lock", "homelab-tools"],
)
def test_the_check_is_red_naming_what_moved(tmp_path, capsys, rel, old, new, key):
    tree = _tree(tmp_path)
    record = _recorded(tmp_path, tree)
    _move(tree, rel, old, new)

    assert bootstrap_kit.main(["check"], record, tree) == FAILED
    out = capsys.readouterr().out
    assert f"does not match this checkout at {key};" in out
    assert bootstrap_kit.REFRESH_COMMAND in out


def test_an_edit_outside_homelab_tools_pins_moves_no_stamp_entry(tmp_path):
    tree = _tree(tmp_path)
    record = _recorded(tmp_path, tree)
    _move(tree, bootstrap_kit.TOOLS_SPEC, "description: ", "description: Edited. ")

    assert bootstrap_kit.main(["check"], record, tree) == OK


def test_the_check_is_red_while_no_kit_is_recorded(tmp_path, capsys):
    record = tmp_path / "bootstrap_kit.stamp"
    record.write_text(bootstrap_kit.HEADER)

    code = bootstrap_kit.main(["check"], record, _tree(tmp_path))

    assert code == FAILED
    assert "records no kit" in capsys.readouterr().out


def test_the_kit_pins_name_the_three_files_the_offline_branch_checks():
    pins = kit_pins(SCRIPT_TEXT, "amd64")
    assert set(pins) == {
        "install.sh",
        NFPM_ARCHIVE,
        "uv-x86_64-unknown-linux-gnu.tar.gz",
    }
    assert pins["install.sh"][1] == bootstrap_kit.script_value(
        SCRIPT_TEXT, "K3S_INSTALL_SHA256"
    )
    assert all(len(sha256) == 64 for _, sha256 in pins.values())


def test_the_arm64_kit_pins_name_the_arm64_archives_at_their_own_digests():
    amd64, arm64 = (
        kit_pins(SCRIPT_TEXT, "amd64"),
        kit_pins(SCRIPT_TEXT, "arm64"),
    )

    assert set(arm64) == {
        "install.sh",
        NFPM_ARCHIVE.replace("x86_64", "arm64"),
        "uv-aarch64-unknown-linux-gnu.tar.gz",
    }
    assert arm64["install.sh"] == amd64["install.sh"]
    assert {s for _, s in arm64.values()} & {s for _, s in amd64.values()} == {
        amd64["install.sh"][1]
    }


def test_a_script_whose_pins_moved_is_refused_rather_than_read_as_no_pin():
    with pytest.raises(CaseFailed, match="no amd64 uv"):
        kit_pins(SCRIPT_TEXT.replace("  uv:\n    amd64:", "  uv:\n    x86:"), "amd64")
    with pytest.raises(CaseFailed, match="sets no K3S_INSTALL_URL"):
        kit_pins(
            SCRIPT_TEXT.replace("K3S_INSTALL_URL=", "K3S_URL_OF_INSTALLER="), "amd64"
        )
