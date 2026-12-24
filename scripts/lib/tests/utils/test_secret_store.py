"""`lib.secret_store`: one answer about a secret, whichever place holds it.

Run: uv run pytest scripts/lib/tests/utils/test_secret_store.py
"""

import json

import pytest

from lib import secret_store
from lib.git_testing import commit, git, init_repo

STORE = "alpha: ENC[a]\nbeta: ENC[b]\nsops:\n  version: 3\n"


def _value(name: str, ciphertext: str) -> str:
    return f"{name}={ciphertext}\nsops_version=3.13.3\n"


def _whole(ciphertext: str) -> str:
    sops = {"age": [{"recipient": "age1x", "enc": "a\nb"}], "version": "3.13.3"}
    return json.dumps({"data": ciphertext, "sops": sops})


@pytest.fixture
def secrets_dir(tmp_path):
    (tmp_path / "secrets.yml").write_text(STORE)
    (tmp_path / "values").mkdir()
    (tmp_path / "values" / "gamma.sops.env").write_text(_value("gamma", "ENC[g]"))
    (tmp_path / "values" / "delta.sops.bin").write_text(_whole("ENC[d]"))
    return tmp_path


def test_the_names_and_ciphertexts_cover_both_places(secrets_dir):
    assert secret_store.names(secrets_dir) == ["alpha", "beta", "delta", "gamma"]
    assert secret_store.whole_names(secrets_dir) == {"delta"}
    assert secret_store.ciphertexts(secrets_dir) == {
        "alpha": "ENC[a]",
        "beta": "ENC[b]",
        "delta": "ENC[d]",
        "gamma": "ENC[g]",
    }


def test_a_name_in_both_places_is_refused_by_name(secrets_dir):
    (secrets_dir / "values" / "beta.sops.env").write_text(_value("beta", "ENC[b2]"))
    with pytest.raises(secret_store.DuplicateSecret, match=r"^beta:"):
        secret_store.names(secrets_dir)
    with pytest.raises(secret_store.DuplicateSecret, match=r"^beta:"):
        secret_store.ciphertexts(secrets_dir)


def test_a_past_revision_reads_what_it_held(tmp_path):
    repo = init_repo(tmp_path / "repo")

    def read(*args: str) -> str:
        return git(repo, *args).stdout

    old = commit(repo, "before", **{"secrets/secrets.yml": STORE})
    new = commit(
        repo,
        "after",
        **{
            "secrets/secrets.yml": "alpha: ENC[a]\n",
            "secrets/values/beta.sops.env": _value("beta", "ENC[moved]"),
            "secrets/values/delta.sops.bin": _whole("ENC[d]"),
        },
    )
    assert secret_store.ciphertexts_at(read, old) == {
        "alpha": "ENC[a]",
        "beta": "ENC[b]",
    }
    assert secret_store.ciphertexts_at(read, new) == {
        "alpha": "ENC[a]",
        "beta": "ENC[moved]",
        "delta": "ENC[d]",
    }
    assert secret_store.value_names_at(read, old) == frozenset()


def test_the_digest_lines_add_each_value_file_in_key_order(secrets_dir):
    source = secrets_dir / "cluster-vars.source"
    source.write_text("# header\nalpha d1\nomega d2 a.manifest\n")
    assert list(secret_store.digest_lines(source).values()) == [
        "alpha d1",
        f"delta {secret_store.digest('ENC[d]')}",
        f"gamma {secret_store.digest('ENC[g]')}",
        "omega d2 a.manifest",
    ]


def test_a_key_with_a_source_line_and_its_own_file_is_refused(secrets_dir):
    source = secrets_dir / "cluster-vars.source"
    source.write_text("gamma d1\n")
    with pytest.raises(secret_store.DuplicateSecret, match=r"^gamma:"):
        secret_store.digest_lines(source)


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
