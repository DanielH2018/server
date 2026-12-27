"""The signing-key gate: which host GitHub verifies, and which it does not.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_signing.py
"""

import json
import subprocess

import pytest

from dev.fanout_lib.account import AGENT, OWN
from dev.fanout_lib.signing import (
    normalize_key,
    registered_signing_keys,
    signing_key_read_command,
    unverified_reason,
)
from lib.git_testing import git, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, path_with

SERVER_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINLm/Wigk9BPb5s+SAPzJFnOzOhyKEWcBf3WbeCqfndo"
)
# Measured with `ssh-keygen -l -f`.
SERVER_FINGERPRINT = "SHA256:cDMo/8UD9tIrQBq05HxlDsmbn6Cy2xmkNOruE64pemE"
OTHER_KEY = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
)
# What a host prints when `user.signingkey` names a PRIVATE key file: the read the gate must
# refuse, and must not echo. Assembled from pieces so gitleaks does not read this test data
# as a committed key.
PRIVATE_BODY = "b3BlbnNzaC1r" + "ZXktdjEA"
PRIVATE_KEY_TEXT = "-----BEGIN OPENSSH " + f"PRIVATE KEY-----\n{PRIVATE_BODY}\n"


def test_normalize_key_is_flagged_on_anything_that_is_not_a_public_key():
    """None on both sides must never compare equal, which is how a gate passes everything."""
    for text in (
        "",
        None,
        "fatal: not a git repository\n",
        PRIVATE_KEY_TEXT,
        "ssh-ed25519\n",
    ):
        assert normalize_key(text) is None


def test_a_registered_key_is_clean():
    registered = frozenset({SERVER_KEY})
    assert (
        unverified_reason("daniel-server", f"{SERVER_KEY} comment\n", registered)
        is None
    )


def test_an_unregistered_key_is_flagged_and_names_its_fingerprint():
    reason = unverified_reason("daniel-server", SERVER_KEY, frozenset({OTHER_KEY}))
    assert reason is not None
    assert "daniel-server" in reason and SERVER_FINGERPRINT in reason
    assert "unknown_key" in reason


@pytest.mark.parametrize(
    "read", ["", None, PRIVATE_KEY_TEXT], ids=["empty", "unread", "private-key"]
)
def test_an_unreadable_key_is_flagged_and_echoes_no_key_material(read):
    reason = unverified_reason("daniel-server", read, frozenset({SERVER_KEY}))
    assert reason is not None and PRIVATE_BODY not in reason


def test_an_empty_registered_set_flags_every_host():
    """A gh reply with no keys must not read as "nothing to check"."""
    assert unverified_reason("daniel-box", SERVER_KEY, frozenset()) is not None


def test_the_registered_keys_are_those_of_both_accounts_a_batch_runs_as(
    tmp_path, monkeypatch
):
    keys = {OWN.author: SERVER_KEY, AGENT.author: OTHER_KEY}
    replies = "".join(
        f"*/{login}/ssh_signing_keys*) echo '{json.dumps([{'key': key}])}' ;;\n"
        for login, key in keys.items()
    )
    gh = f'#!/bin/sh\ncase "$*" in\n{replies}esac\n'
    monkeypatch.setenv("PATH", path_with(fake_bin(tmp_path / "bin", gh=gh)))
    assert registered_signing_keys() == {SERVER_KEY, OTHER_KEY}


def _run_key_read(tmp_path, signingkey: str) -> str:
    """Run the real key read in bash, from outside the repo that sets `user.signingkey`."""
    repo = init_repo(tmp_path / "repo")
    git(repo, "config", "user.signingkey", signingkey)
    proc = subprocess.run(
        ["bash", "-c", signing_key_read_command(str(repo))],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=scrubbed_env(HOME=str(tmp_path)),
        check=False,
        timeout=10,
    )
    assert proc.returncode == 0
    return proc.stdout


def test_a_private_key_path_reads_the_public_key_beside_it(tmp_path):
    """The `claude` agent user's shape: the read printed the private key's 13 lines."""
    private = tmp_path / "git_signing_ed25519"
    private.write_text(PRIVATE_KEY_TEXT)
    (tmp_path / "git_signing_ed25519.pub").write_text(
        f"{SERVER_KEY} claude@daniel-box\n"
    )
    out = _run_key_read(tmp_path, str(private))
    assert normalize_key(out) == SERVER_KEY
    assert PRIVATE_BODY not in out


def test_a_private_key_path_with_no_public_key_beside_it_prints_nothing(tmp_path):
    private = tmp_path / "git_signing_ed25519"
    private.write_text(PRIVATE_KEY_TEXT)
    assert _run_key_read(tmp_path, str(private)) == ""


def test_a_public_key_path_and_a_literal_key_still_read(tmp_path):
    public = tmp_path / "key.pub"
    public.write_text(f"{SERVER_KEY} ubuntu@daniel-server\n")
    assert normalize_key(_run_key_read(tmp_path, "~/key.pub")) == SERVER_KEY
    assert normalize_key(_run_key_read(tmp_path, SERVER_KEY)) == SERVER_KEY


@pytest.mark.parametrize(
    "key",
    [
        "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTY",
        "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29t",
    ],
)
def test_normalize_key_accepts_every_type_github_takes_as_a_signing_key(key):
    """A rotation to ecdsa or a hardware key must not empty the registered set."""
    assert normalize_key(f"{key} ubuntu@somewhere\n") == key
