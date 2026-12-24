"""Tests for the git-derived rotation dates in scripts/secrets_mgmt/git_dates.py.

The derivation runs over scratch repositories, so nothing here reads the real history or the
encrypted store. The two halves that matter are which commits count as a rotation, and
`advance_last_rotated`'s advance-only rule, which is what stops `sync` ever CREATING an
overdue secret.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_git_dates.py
"""

import datetime as dt
import json

import pytest

from lib.git_testing import git, init_repo, scrubbed_env
from secrets_mgmt.git_dates import advance_last_rotated, derived_rotation_dates
from secrets_mgmt.rotation_tools import RotationTools
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry


def _env(name: str, value: str, reader: str = "age1one") -> dict[str, str]:
    """`name`'s file in the dotenv format, holding ciphertext that stands for `value`."""
    lines = f"{name}=ENC[{value}]\nsops_age__list_0__map_recipient={reader}\n"
    return {f"{name}.sops.env": lines}


def _bin(name: str, value: str) -> dict[str, str]:
    """`name`'s file in the binary format."""
    sops = {"age": [{"recipient": "age1one"}]}
    return {f"{name}.sops.bin": json.dumps({"data": f"ENC[{value}]", "sops": sops})}


@pytest.fixture
def history(tmp_path):
    """`history(*revisions)`: the dates derived after one commit per revision.

    Each revision is the whole of `secrets/values/`, file name to text. The first is committed
    on 2026-01-01, the next on 2026-02-01, and so on.
    """
    repo = init_repo(tmp_path / "repo")
    values = repo / "secrets" / "values"

    def dates(*revisions: dict[str, str]) -> dict[str, dt.date]:
        for month, files in enumerate(revisions, 1):
            values.mkdir(parents=True, exist_ok=True)
            for path in values.iterdir():
                path.unlink()
            for name, text in files.items():
                (values / name).write_text(text)
            git(repo, "add", "-A")
            env = scrubbed_env(GIT_AUTHOR_DATE=f"2026-{month:02}-01T12:00:00Z")
            git(repo, "commit", "-q", "-m", str(month), "--no-gpg-sign", env=env)
        return derived_rotation_dates(
            RotationTools(git=lambda *args: git(repo, *args).stdout)
        )

    return dates


@pytest.mark.parametrize("form", [_env, _bin])
def test_the_newest_commit_that_changed_the_value_dates_the_secret(history, form):
    assert history(
        form("tok", "1"),
        form("tok", "2"),
        form("tok", "3"),
        form("tok", "3") | _env("other_tok", "1"),
    ) == {"tok": dt.date(2026, 3, 1)}


@pytest.mark.parametrize(
    "after",
    [
        _env("tok", "1") | _env("fresh_tok", "2"),
        _env("renamed_tok", "2"),
        _bin("tok", "2"),
        _env("tok", "2", reader="age1two"),
        {},
    ],
    ids=["new-secret", "rename", "new-format", "new-reader", "removal"],
)
def test_a_commit_that_gives_no_secret_a_new_value_dates_nothing(history, after):
    """A rename, a new format and a new reader each encrypt the same value again."""
    assert history(_env("tok", "1"), after) == {}


def test_a_rotation_before_or_after_such_a_commit_still_counts(history):
    assert history(
        _env("early_tok", "1") | _env("old_tok", "1"),
        _env("early_tok", "2") | _env("old_tok", "1"),
        _env("early_tok", "3", reader="age1two") | _env("late_tok", "1"),
        _env("early_tok", "3", reader="age1two") | _env("late_tok", "2"),
    ) == {"early_tok": dt.date(2026, 2, 1), "late_tok": dt.date(2026, 4, 1)}


def test_advance_moves_a_stale_date_forward():
    reg = Registry({"tok": Entry("assisted", dt.date(2025, 8, 24))})
    advanced = advance_last_rotated(reg, {"tok": dt.date(2026, 3, 13)})
    assert advanced == [("tok", "2025-08-24", "2026-03-13")]
    assert reg.entries["tok"].last_rotated == dt.date(2026, 3, 13)


def test_advance_never_moves_a_date_backward():
    """Advance-only is what stops this creating an overdue secret.

    A registry date newer than git's — a rotation recorded before its commit landed — must survive.
    """
    reg = Registry({"tok": Entry("assisted", dt.date(2026, 8, 25))})
    assert advance_last_rotated(reg, {"tok": dt.date(2026, 3, 13)}) == []
    assert reg.entries["tok"].last_rotated == dt.date(2026, 8, 25)


def test_advance_ignores_secrets_git_has_no_date_for():
    reg = Registry({"tok": Entry("assisted", dt.date(2025, 8, 24))})
    assert advance_last_rotated(reg, {}) == []
    assert reg.entries["tok"].last_rotated == dt.date(2025, 8, 24)
