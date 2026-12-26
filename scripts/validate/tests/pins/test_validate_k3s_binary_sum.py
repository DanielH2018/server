"""The k3s binary-sum co-change check (H6.3e): a version bump must carry a new sum.

Run: uv run pytest scripts/validate/tests/pins/test_validate_k3s_binary_sum.py
"""

from pathlib import Path

import pytest
from lib import yaml_fast
from lib.git_testing import commit, init_repo
from lib.json_types import as_object
from lib.repo_paths import SYSTEM_UPGRADE_DEFAULTS

from validate import k3s_binary_sum as sut

PATH = "defaults.yml"
SUM_A, SUM_B = "a" * 64, "b" * 64


def _doc(version: str, digest: str) -> str:
    return f"k3s_version: {version}\nk3s_binary_sha256_amd64: {digest}\n"


def _commit(repo: Path, text: str, path: str = PATH) -> str:
    return commit(repo, "step", **{path: text})


@pytest.fixture
def repo(tmp_path) -> Path:
    return init_repo(tmp_path)


def test_a_bump_that_moves_the_sum_is_clean(repo, capsys):
    base = _commit(repo, _doc("v1.37.1+k3s1", SUM_A))
    head = _commit(repo, _doc("v1.37.2+k3s1", SUM_B))
    assert sut.check(base, head, repo, PATH) == sut.CLEAN
    assert "keeps the version and sum together" in capsys.readouterr().out


def test_a_bump_that_leaves_the_sum_is_flagged(repo, capsys):
    base = _commit(repo, _doc("v1.37.1+k3s1", SUM_A))
    head = _commit(repo, _doc("v1.37.2+k3s1", SUM_A))
    assert sut.check(base, head, repo, PATH) == sut.REFUSED
    assert "k3s_binary_sha256_amd64 did not" in capsys.readouterr().err


def test_a_malformed_sum_is_flagged(repo):
    base = _commit(repo, _doc("v1.37.1+k3s1", SUM_A))
    head = _commit(repo, _doc("v1.37.1+k3s1", "abc123"))
    assert sut.check(base, head, repo, PATH) == sut.REFUSED


@pytest.mark.parametrize(
    ("base_path", "head_text"),
    [
        pytest.param(
            "elsewhere.yml", _doc("v1.37.2+k3s1", SUM_B), id="no-file-at-base"
        ),
        pytest.param(PATH, "k3s_version: v1.37.2+k3s1\n", id="no-sum-at-head"),
    ],
)
def test_a_key_missing_at_one_side_is_unjudged(repo, base_path, head_text):
    base = _commit(repo, _doc("v1.37.1+k3s1", SUM_A), base_path)
    head = _commit(repo, head_text)
    assert sut.check(base, head, repo, PATH) == sut.UNJUDGED


def test_the_real_defaults_hold_both_keys_in_shape():
    """Names the real file as the member the check must find."""
    data: dict = as_object(
        yaml_fast.safe_load(SYSTEM_UPGRADE_DEFAULTS.read_text()), "defaults/main.yml"
    )
    keys = {k: data[k] for k in (sut.VERSION_KEY, sut.SUM_KEY)}
    assert sut.problems(keys, keys) == []
