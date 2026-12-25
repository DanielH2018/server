"""`lib.secret_store`: one answer about a secret, whichever format its file has.

Run: uv run pytest scripts/lib/tests/utils/test_secret_store.py
"""

import json

import pytest

from lib import secret_store
from lib.git_testing import commit, git, init_repo


def _value(name: str, ciphertext: str) -> str:
    return f"{name}={ciphertext}\nsops_version=3.13.3\n"


def _whole(ciphertext: str) -> str:
    sops = {"age": [{"recipient": "age1x", "enc": "a\nb"}], "version": "3.13.3"}
    return json.dumps({"data": ciphertext, "sops": sops})


@pytest.fixture
def secrets_dir(tmp_path):
    (tmp_path / "values").mkdir()
    (tmp_path / "values" / "gamma.sops.env").write_text(_value("gamma", "ENC[g]"))
    (tmp_path / "values" / "delta.sops.bin").write_text(_whole("ENC[d]"))
    return tmp_path


def test_the_names_and_digests_cover_both_formats(secrets_dir):
    assert secret_store.names(secrets_dir) == ["delta", "gamma"]
    assert secret_store.whole_names(secrets_dir) == {"delta"}
    assert secret_store.digests(secrets_dir) == {
        "delta": secret_store.digest("ENC[d]"),
        "gamma": secret_store.digest("ENC[g]"),
    }


def test_a_file_without_its_own_key_is_refused_by_name(secrets_dir):
    (secrets_dir / "values" / "beta.sops.env").write_text(_value("bta", "ENC[b]"))
    with pytest.raises(ValueError, match="beta"):
        secret_store.digests(secrets_dir)


def test_a_past_revision_reads_what_it_held(tmp_path):
    repo = init_repo(tmp_path / "repo")

    def read(*args: str) -> str:
        return git(repo, *args).stdout

    path = "secrets/values/delta.sops.bin"
    old = commit(repo, "before", **{path: _whole("ENC[d]")})
    new = commit(repo, "after", **{path: _whole("ENC[d2]")})
    held = [
        secret_store.ciphertext(secret_store.sealed_at(read, rev, path), "delta")
        for rev in (old, new)
    ]
    assert held == ["ENC[d]", "ENC[d2]"]


def test_a_whole_file_reads_as_the_dotenv_sops_would_write():
    assert secret_store.dotenv_form(
        _whole("ENC[d]"), "delta.sops.bin"
    ).splitlines() == [
        "delta=ENC[d]",
        "sops_age__list_0__map_recipient=age1x",
        "sops_age__list_0__map_enc=a\\nb",
        "sops_version=3.13.3",
    ]


def test_a_key_the_json_repeats_is_not_dropped():
    text = '{"data": "plaintext", "data": "ENC[d]", "sops": {}}'
    lines = secret_store.dotenv_form(text, "delta.sops.bin").splitlines()
    assert lines == ["delta=plaintext", "delta=ENC[d]"]


def test_the_live_tree_names_a_known_secret():
    assert "email" in secret_store.names()
