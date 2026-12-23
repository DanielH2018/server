"""Tests for the git-derived rotation dates in scripts/secrets_mgmt/git_dates.py.

Every test drives a synthetic history through `RotationTools.git`, or a scratch repository, so
nothing here reads the real repository or the encrypted store. The two halves that matter are the derivation itself
(a value changed, versus a file merely reordered) and `advance_last_rotated`'s advance-only
rule, which is what stops the derivation ever CREATING an overdue secret.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_git_dates.py
"""

import datetime as dt
import subprocess
from dataclasses import replace

import pytest
import yaml

from _rotation_fakes import Fakes, build_tools
from lib.git_testing import git, init_repo, scrubbed_env
from secrets_mgmt.git_dates import (
    advance_last_rotated,
    ciphertext_rotation_dates,
    derived_rotation_dates,
    historical_names,
    revived_departures,
    undeclared_departures,
)
from secrets_mgmt.secrets_lib.registry_model import Entry, Registry


def _history_tools(revs):
    """A `RotationTools` whose git reads `revs`: newest-first (sha, "YYYY-MM-DD", blob)."""
    return build_tools(Fakes(history=revs))[0]


def test_derived_date_is_the_commit_that_changed_the_value():
    tools = _history_tools(
        [
            ("c", "2026-08-01", {"tok": "ENC[new]"}),
            ("b", "2026-05-01", {"tok": "ENC[old]"}),
            ("a", "2026-01-01", {"tok": "ENC[old]"}),
        ]
    )
    assert ciphertext_rotation_dates(tools)["tok"] == dt.date(2026, 8, 1)


def test_unchanged_value_dates_to_the_oldest_revision():
    tools = _history_tools(
        [
            ("b", "2026-08-01", {"tok": "ENC[same]"}),
            ("a", "2026-01-01", {"tok": "ENC[same]"}),
        ]
    )
    assert ciphertext_rotation_dates(tools)["tok"] == dt.date(2026, 1, 1)


def test_reordering_does_not_count_as_a_rotation():
    """A regroup rewrites most of the file's lines while changing no value.

    Comparing the parsed value per key is what stops that marking every secret freshly rotated.
    """
    tools = _history_tools(
        [
            ("b", "2026-08-01", {"b_tok": "ENC[b]", "a_tok": "ENC[a]"}),
            ("a", "2026-01-01", {"a_tok": "ENC[a]", "b_tok": "ENC[b]"}),
        ]
    )
    dates = ciphertext_rotation_dates(tools)
    assert dates["a_tok"] == dt.date(2026, 1, 1)
    assert dates["b_tok"] == dt.date(2026, 1, 1)


def test_a_rename_is_not_a_rotation():
    """SOPS binds a value's ciphertext to its key path, so a rename re-encrypts it.

    Reject half of the `RENAMED_FROM` rule. Without it the rename commit dates the secret to
    itself, which advances `last_rotated` to the rename and overstates the credential's
    freshness by however long it had really been sitting there.
    """
    tools = _history_tools(
        [
            ("c", "2026-09-09", {"longhorn_b2_key_id": "ENC[rekeyed]"}),
            ("b", "2026-05-29", {"kopia_b2_key_id": "ENC[old]"}),
            ("a", "2026-01-01", {"kopia_b2_key_id": "ENC[older]"}),
        ]
    )
    assert "longhorn_b2_key_id" not in ciphertext_rotation_dates(tools)


def test_a_rotation_after_a_rename_is_still_derived():
    """Accept half: once both revisions spell the key the new way, the rule is out of the path."""
    tools = _history_tools(
        [
            ("d", "2026-11-02", {"longhorn_b2_key_id": "ENC[rotated]"}),
            ("c", "2026-09-09", {"longhorn_b2_key_id": "ENC[rekeyed]"}),
            ("b", "2026-05-29", {"kopia_b2_key_id": "ENC[old]"}),
        ]
    )
    assert ciphertext_rotation_dates(tools)["longhorn_b2_key_id"] == dt.date(
        2026, 11, 2
    )


def test_an_unrelated_new_secret_still_dates_to_its_introduction():
    """A key absent from the older revision and NOT a recorded rename dates to where it appeared.

    This is what stops `rotation_evidence` degrading into "absence is never evidence".
    """
    tools = _history_tools(
        [
            ("b", "2026-08-01", {"tok": "ENC[a]", "fresh_tok": "ENC[b]"}),
            ("a", "2026-01-01", {"tok": "ENC[a]"}),
        ]
    )
    assert ciphertext_rotation_dates(tools)["fresh_tok"] == dt.date(2026, 8, 1)


def _stable_keys(n: int, prefix: str = "tok") -> dict[str, str]:
    """`n` keys whose ciphertext never changes, to pad a synthetic history to realistic size."""
    return {f"{prefix}{i}": f"ENC[stable{i}]" for i in range(n)}


def test_reencrypt_guard_does_not_fire_on_an_ordinary_rotation():
    """Accept half: one key of many rotating for real must still date to its own commit.

    Only 1 of 10 shared keys changes here (10%), far below the 90% threshold, so the guard
    must not suppress it.
    """
    stable = _stable_keys(9)
    tools = _history_tools(
        [
            ("b", "2026-08-01", {"rotated": "ENC[new]", **stable}),
            ("a", "2026-01-01", {"rotated": "ENC[old]", **stable}),
        ]
    )
    assert ciphertext_rotation_dates(tools)["rotated"] == dt.date(2026, 8, 1)


def test_reencrypt_guard_suppresses_the_reencrypt_but_finds_the_real_earlier_rotation():
    """Reject half: a commit that changes every shared key's ciphertext is not 10 for 10 rotations.

    The guard must carry the walk past it to the real, earlier rotation one commit further back — a
    commit re-encrypted everything, but `arr_discord_webhook_url` had genuinely rotated days
    before.
    """
    stable = _stable_keys(9)
    tools = _history_tools(
        [
            # Whole-file re-encrypt: every shared key gets fresh ciphertext, though only "rotated"
            # changed.
            (
                "d",
                "2026-09-09",
                {
                    "rotated": "ENC[rekeyed]",
                    **{k: f"{v}-rekeyed" for k, v in stable.items()},
                },
            ),
            ("c", "2026-06-01", {"rotated": "ENC[real-rotation]", **stable}),
            ("b", "2026-01-01", {"rotated": "ENC[original]", **stable}),
        ]
    )
    dates = ciphertext_rotation_dates(tools)
    assert dates["rotated"] == dt.date(2026, 6, 1)
    assert dates["tok0"] == dt.date(2026, 1, 1)


def test_a_key_introduced_at_a_reencrypt_commit_still_dates_to_it():
    """A key added at a whole-file re-encrypt commit is a real introduction, not noise.

    It must date to that commit — the `healthchecks_api_read_only_key` shape: a key
    added on the same commit that re-encrypted everything else.
    """
    stable = _stable_keys(10)
    tools = _history_tools(
        [
            (
                "c",
                "2026-09-09",
                {
                    "new_tok": "ENC[created]",
                    **{k: f"{v}-rekeyed" for k, v in stable.items()},
                },
            ),
            ("b", "2026-05-01", stable),
        ]
    )
    dates = ciphertext_rotation_dates(tools)
    assert dates["new_tok"] == dt.date(2026, 9, 9)
    assert dates["tok0"] == dt.date(2026, 5, 1)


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


def test_derivation_failure_degrades_to_recorded_dates():
    """A cron that cannot read git must fall back, not fail — a broken derivation taking
    the monitor down would be a worse outage than the drift it corrects."""
    tools = build_tools(Fakes(git_error=subprocess.CalledProcessError(128, "git")))[0]
    assert derived_rotation_dates(tools) == {}


# Departed names: the tables RENAMED_FROM and RETIRED must cover

_RENAMED = {"new_tok": "old_tok"}
_RETIRED = frozenset({"dead_tok"})


def test_historical_names_unions_every_revision():
    """A key dropped early and one added late are both history; neither is at HEAD alone."""
    tools = _history_tools(
        [
            ("c", "2026-08-01", {"late_tok": "ENC[c]"}),
            ("b", "2026-05-01", {"mid_tok": "ENC[b]"}),
            ("a", "2026-01-01", {"early_tok": "ENC[a]", "mid_tok": "ENC[a]"}),
        ]
    )
    assert historical_names(tools) == {"early_tok", "mid_tok", "late_tok"}


def test_a_departure_both_tables_explain_is_clean():
    history = {"old_tok", "dead_tok", "live_tok"}
    current = {"new_tok", "live_tok"}
    assert (
        undeclared_departures(history, current, renamed_from=_RENAMED, retired=_RETIRED)
        == set()
    )


def test_a_rename_without_a_renamed_from_entry_is_flagged():
    """The issue's red proof: a key renamed with no table entry is a silent clock reset."""
    history = {"old_tok", "live_tok"}
    current = {"new_tok", "live_tok"}
    assert undeclared_departures(
        history, current, renamed_from={}, retired=_RETIRED
    ) == {"old_tok"}


def test_a_store_holding_no_listed_departure_is_clean():
    current = {"new_tok", "live_tok"}
    assert revived_departures(current, renamed_from=_RENAMED, retired=_RETIRED) == set()


def test_a_revived_listed_departure_is_flagged():
    """A `RENAMED_FROM` source back in the store turns the live key into a rename boundary."""
    current = {"old_tok", "new_tok", "dead_tok"}
    assert revived_departures(current, renamed_from=_RENAMED, retired=_RETIRED) == {
        "old_tok",
        "dead_tok",
    }


# A secret in its own file, read out of a scratch repository


@pytest.fixture
def moved_tools(tmp_path):
    """Three commits: all in `secrets.yml`, then a move with three new files, then the changes."""
    repo = init_repo(tmp_path / "repo")

    def commit_on(day: str, store: dict[str, str], **own: str | None) -> None:
        """`own` maps a name to its file's text, or to None to delete the file."""
        values = repo / "secrets" / "values"
        values.mkdir(parents=True, exist_ok=True)
        (values.parent / "secrets.yml").write_text(yaml.safe_dump(store))
        for name, text in own.items():
            path = values / f"{name}.sops.env"
            path.unlink() if text is None else path.write_text(f"{name}={text}\n")
        git(repo, "add", "-A")
        env = scrubbed_env(GIT_AUTHOR_DATE=f"{day}T12:00:00Z")
        git(repo, "commit", "-q", "-m", day, "--no-gpg-sign", env=env)

    commit_on("2026-01-01", {"stays": "ENC[s]", "moved": "ENC[m]", "rotated": "ENC[r]"})
    commit_on(
        "2026-03-01",
        {"stays": "ENC[s]"},
        moved="ENC[m2]",
        rotated="ENC[r2]",
        fresh="ENC[f]\nsops_reader=one",
        dropped="ENC[d]",
        kopia_b2_key_id="ENC[k]",
    )
    commit_on(
        "2026-06-01",
        {"stays": "ENC[s]"},
        rotated="ENC[r3]",
        fresh="ENC[f]\nsops_reader=two",
        dropped=None,
        kopia_b2_key_id=None,
        longhorn_b2_key_id="ENC[k2]",
    )
    return replace(build_tools(Fakes())[0], git=lambda *args: git(repo, *args).stdout)


def test_a_new_value_in_its_own_file_is_a_rotation(moved_tools):
    dates = derived_rotation_dates(moved_tools)
    assert dates["rotated"] == dt.date(2026, 6, 1)
    assert dates["stays"] == dt.date(2026, 1, 1)


def test_a_move_a_rename_and_a_new_reader_are_not_rotations(moved_tools):
    """Each one writes the file again, and the credential is the same one."""
    dates = derived_rotation_dates(moved_tools)
    assert dates["moved"] == dt.date(2026, 1, 1)
    assert "longhorn_b2_key_id" not in dates
    assert dates["fresh"] == dt.date(2026, 3, 1)


def test_historical_names_cover_a_deleted_file(moved_tools):
    assert historical_names(moved_tools) == {
        "stays",
        "moved",
        "rotated",
        "fresh",
        "dropped",
        "kopia_b2_key_id",
        "longhorn_b2_key_id",
    }


def test_the_git_fake_names_an_unscripted_ref_with_its_argv():
    """The red-proof half.

    A `KeyError('deadbeef')` reads as "that sha is not in this history" — a plausible answer —
    where the sibling fakes (`_findings_fakes.py`, `_land_fakes.py`, `_deploy_fakes.py`) raise a
    named `AssertionError` carrying the argv, which reads as "this call was never scripted".
    """
    tools = build_tools(Fakes(history=[]))[0]
    with pytest.raises(AssertionError) as caught:
        tools.git("show", "deadbeef:secrets/secrets.yml")
    assert "unscripted git call" in str(caught.value)
    assert "deadbeef" in str(caught.value)


def test_the_git_fake_rejects_an_unscripted_verb():
    """An unscripted VERB fell through to the blob lookup and raised the same bare KeyError.

    The ref is one the history DOES carry, so only the verb clause of the guard can fire —
    otherwise this test and the one above would prove the same branch twice.
    """
    history = [("deadbeef", "2026-01-01", {"a_token": "x"})]
    tools = build_tools(Fakes(history=history))[0]
    with pytest.raises(AssertionError) as caught:
        tools.git("rev-parse", "deadbeef:secrets/secrets.yml")
    assert "rev-parse" in str(caught.value)
