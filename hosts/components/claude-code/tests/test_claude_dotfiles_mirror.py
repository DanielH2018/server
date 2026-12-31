"""claude_dotfiles_mirror.run against a real origin repo and real SSH-signed tags in tmp_path.

The signature check is the module's whole job, so these sign with ssh-keygen keys rather than
stub git: an allowed key, a second key the signers file does not name, and a lightweight tag.
"""

import json
import subprocess

import claude_dotfiles_mirror as mirror
import pytest
from _host_packages import installed_check_list
from lib.git_testing import git_out, init_repo


def _key(tmp_path, name):
    path = tmp_path / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(path)],
        check=True,
        timeout=60,
    )
    return path


@pytest.fixture
def world(tmp_path):
    origin = init_repo(tmp_path / "origin", branch="main")
    allowed, other = _key(tmp_path, "allowed"), _key(tmp_path, "other")
    signers = tmp_path / "allowed_signers"
    public = (tmp_path / "allowed.pub").read_text().strip()
    signers.write_text(f'operator namespaces="git" {public}\n')
    config = {"repo": str(origin), "allowed_signers": str(signers)}
    return origin, allowed, other, config, tmp_path / "state"


def _commit(origin, message):
    git_out(origin, "commit", "-q", "--allow-empty", "-m", message)
    return git_out(origin, "rev-parse", "HEAD")


def _tag(origin, name, key=None, at="HEAD"):
    if key is None:
        git_out(origin, "tag", name, at)
        return
    git_out(
        origin, "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
        "tag", "-s", "-m", name, name, at,
    )  # fmt: skip


def _record(state):
    return json.loads((state / "verified.json").read_text())


@pytest.mark.parametrize("signer", ["other", None], ids=["another key", "lightweight"])
def test_a_tag_without_the_operators_signature_is_refused(world, signer):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    origin, _, other, config, state = world
    _commit(origin, "one")
    _tag(origin, "t2-1", other if signer else None)
    ok, _ = mirror.run(config, state)
    assert not ok
    assert not (state / "verified.json").exists()


def test_a_newer_tag_on_an_older_commit_is_refused_and_the_last_is_kept(world):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    origin, allowed, _, config, state = world
    first = _commit(origin, "one")
    second = _commit(origin, "two")
    _tag(origin, "t2-2", allowed)
    assert mirror.run(config, state)[0]
    git_out(origin, "checkout", "-q", "-b", "side", first)
    _commit(origin, "side")
    _tag(origin, "t2-3", allowed)
    ok, line = mirror.run(config, state)
    assert not ok and "does not descend" in line
    assert _record(state)["commit"] == second


def test_a_signed_descendant_tag_moves_the_record_forward(world):
    # fact: docs/claude/sessions/claude-code-host-units.md#Autonomous-role contract (`claude-dotfiles-mirror`, the verified dotfiles tag for T2)
    origin, allowed, _, config, state = world
    _commit(origin, "one")
    _tag(origin, "t2-1", allowed)
    assert mirror.run(config, state)[0]
    newer = _commit(origin, "two")
    _tag(origin, "t2-2", allowed)
    assert mirror.run(config, state) == (True, f"verified tag t2-2 at {newer[:12]}")
    assert _record(state)["commit"] == newer


def test_the_textfile_dates_the_recorded_tags_signature(world, tmp_path, monkeypatch):
    origin, allowed, _, config, state = world
    _commit(origin, "one")
    _tag(origin, "t2-1", allowed)
    config |= {"state_dir": str(state)}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    monkeypatch.setenv("TEXTFILE_DIR", str(tmp_path))
    monkeypatch.setenv("CHECK_LIST", installed_check_list(tmp_path))

    assert mirror.main(["claude_dotfiles_mirror.py", str(config_path)]) == 0

    signed = git_out(
        origin, "for-each-ref", "--format=%(creatordate:unix)", "refs/tags/t2-1"
    )
    written = (tmp_path / "claude-dotfiles-mirror.prom").read_text()
    assert (
        f"\nhomelab_claude_dotfiles_tag_signed_timestamp_seconds {signed}\n" in written
    )
