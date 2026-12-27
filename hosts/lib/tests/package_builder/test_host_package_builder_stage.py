"""The builder's `published/` record: a package counts as published only once the signer can take it.

A `shutil.copytree` that raises on the Pi package's dangling `timers.target.wants` link
after copying every other file leaves `stage()` short of `state["staged"] = ...`, and the
next run reads the Pi package as already published and deletes its staged `.deb`. The render
here ships the same link.

Run: uv run pytest hosts/lib/tests/package_builder/test_host_package_builder_stage.py
"""

import json
import os
from pathlib import Path

import host_package_builder as hb
from test_host_package_builder import GREEN, git, metric
from test_host_package_builder import builder as make_builder
from test_host_package_builder_rollout import HostsBuilder, Prom, debs, edit, sign

PI = "hosts/daniel-pi0"
LINK = Path("root/wants/x.timer")


class LinkedBuilder(HostsBuilder):
    """The rollout fixture's render, with the Pi package carrying a link into a sibling package."""

    def render(self, tree: Path, out: Path) -> None:
        super().render(tree, out)
        if (out / PI).is_dir():
            (out / PI / LINK).parent.mkdir(parents=True)
            os.symlink("../x.timer", out / PI / LINK)


def go(lab, cls=LinkedBuilder, **overrides) -> int:
    """One run with every commit green; returns the exit code."""
    origin, _state, etc, github = lab
    for sha in git(origin.path, "rev-list", "master").split():
        github.runs[sha] = GREEN
    b = make_builder(lab, cls=cls, **overrides)
    b.release_path = etc / "release"
    b.prom_fetch = Prom()
    return b.main()


def recorded(state: Path) -> list[str]:
    return json.loads((state / "state.json").read_text()).get("staged", [])


def test_a_package_with_a_dangling_link_is_published_whole_and_staged(lab):
    origin, state, _, _ = lab
    edit(origin, "daniel-pi0", "pi 1")
    assert go(lab) == 0
    link = state / "published" / PI / LINK
    assert link.is_symlink() and os.readlink(link) == "../x.timer"
    assert "homelab-daniel-pi0" in debs(state)
    assert metric(state)[0] == "ok"


def test_a_symlink_s_target_is_part_of_the_comparison(tmp_path):
    left, right = tmp_path / "left", tmp_path / "right"
    for tree in (left, right):
        tree.mkdir()
        os.symlink("../x.timer", tree / "link")
    assert hb.tree_files(left) == hb.tree_files(right)
    (right / "link").unlink()
    os.symlink("../y.timer", right / "link")
    assert hb.tree_files(left) != hb.tree_files(right), (
        "a retargeted link reads unchanged"
    )
    (right / "link").unlink()
    assert hb.tree_files(left) != hb.tree_files(right), "a removed link reads unchanged"


class FailsAfterPublish(LinkedBuilder):
    """A run that raises once `stage()` has copied the renders into published/."""

    def note_rollout(self, deferred, gate) -> None:
        raise OSError("the disk went away after the published/ copy")


def test_a_run_that_fails_after_publishing_leaves_the_package_to_stage_again(
    lab, capsys
):
    origin, state, _, _ = lab
    edit(origin, "daniel-box", "box 1")
    assert go(lab) == 0
    sign(state)
    assert recorded(state) == ["hosts/daniel-box", "packages/homelab-updater"]

    edit(origin, "daniel-pi0", "pi 1")
    assert go(lab, cls=FailsAfterPublish) == 1
    assert metric(state)[0] == "build"
    # The cause must reach the journal, because systemd's own lines do not name it.
    assert "OSError: the disk went away" in capsys.readouterr().err
    # The signer never ran: the failed run exited 1. Its deb sits in staged/ and is recorded.
    assert "homelab-daniel-pi0" in debs(state) and PI in recorded(state)

    assert go(lab) == 0
    assert "homelab-daniel-pi0" in debs(state), "the retry dropped the Pi's deb"


def test_a_deferred_package_leaves_published_so_it_builds_when_the_gate_closes(lab):
    origin, state, etc, _ = lab
    edit(origin, "daniel-pi0", "pi 1")
    assert go(lab) == 0, "one changed host package opens no gate"
    assert "homelab-daniel-pi0" in debs(state)
    # No sign(): the signer has not taken the Pi's deb when the next commit lands.
    edit(origin, "daniel-server", "server 1")
    gate_sha = edit(origin, "daniel-box", "box 1")
    assert go(lab) == 0
    assert debs(state) == ["homelab-daniel-server", "homelab-updater"], "canary alone"
    assert not (state / "published" / "hosts" / "daniel-pi0").exists()
    sign(state)

    (etc / "release").write_text(gate_sha + "\n")
    assert go(lab) == 0
    # No second canary: the Pi and the box stage together.
    assert debs(state) == ["homelab-daniel-box", "homelab-daniel-pi0"]


def test_the_token_is_masked_in_a_logged_failure():
    exc = RuntimeError("git fetch https://x:ghp_secret@github.com failed")
    assert "ghp_secret" not in hb.describe(exc, "ghp_secret")
