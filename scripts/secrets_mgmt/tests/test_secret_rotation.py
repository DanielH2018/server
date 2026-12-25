"""Tests for the secret_rotation.py CLI — the subcommands and what they push, write and skip.

The logic each subcommand runs on is tested beside it: test_secret_classify.py,
test_secret_registry.py, test_secret_consumers.py, test_secret_git_dates.py, and
test_rotation_tools.py for the process boundaries. What is left here is the CLI's own
behaviour — the audit's summary line and verdict, its refusal of a tier with no cadence, and
`record`.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_rotation.py
"""

import argparse
import copy
import datetime as dt
import subprocess
from dataclasses import replace

import pytest

from lib import yaml_fast
from lib.json_types import as_object

from secrets_mgmt import secret_rotation as sr
from _rotation_fakes import Fakes, build_tools, named_calls
from secrets_mgmt.secrets_lib.registry_model import Entry, parse_registry
from secrets_mgmt.secrets_lib.secret_registry import audit, due_date


def _plain(*entries):
    """The registry file's plain shape, which `Fakes.registry` holds."""
    return {
        "entries": {
            name: {"tier": tier, "last_rotated": lr} for name, tier, lr in entries
        }
    }


def _reg(*entries):
    return parse_registry(_plain(*entries))


def test_audit_summary_names_overdue_secrets():
    # The summary line must NAME which secret is overdue, so the journal says what to rotate.
    today = dt.date(2026, 6, 11)
    reg = _reg(
        ("secret_rotation_push_token", "assisted", "2025-01-01"),
        ("fresh_push_token", "assisted", "2026-06-01"),
    )
    summary = sr.audit_summary(audit(reg, today), [], [])
    assert "secret_rotation_push_token" in summary
    assert "1 assisted" in summary


def test_audit_summary_clean_when_nothing_overdue():
    today = dt.date(2026, 6, 11)
    reg = _reg(("fresh_push_token", "assisted", "2026-06-01"))
    assert (
        sr.audit_summary(audit(reg, today), [], [])
        == "all secrets within rotation window"
    )


def _audit_verdict_args():
    return argparse.Namespace(verdict=True, check=False, extra_down=None, all=False)


def test_audit_verdict_exits_nonzero_on_a_down_audit(capsys):
    # The daily audit's Restart=on-failure reruns it while red and its wrapper writes the exit code
    # as the textfile verdict, so a `down` audit must exit non-zero.
    tools, _ = build_tools(
        Fakes(
            registry=_plain(("stale_push_token", "assisted", "2025-01-01")),
            names=["stale_push_token"],
        )
    )
    assert sr.cmd_audit(_audit_verdict_args(), tools) == 1
    assert "audit: verdict=down 1 secret(s) overdue" in capsys.readouterr().out


def test_audit_verdict_exits_zero_on_an_up_audit(capsys):
    tools, _ = build_tools(
        Fakes(
            registry=_plain(("fresh_push_token", "assisted", "2026-09-01")),
            names=["fresh_push_token"],
        )
    )
    assert sr.cmd_audit(_audit_verdict_args(), tools) == 0
    assert (
        "audit: verdict=up all secrets within rotation window"
        in capsys.readouterr().out
    )


def test_audit_summary_caps_the_overdue_name_list():
    today = dt.date(2026, 6, 11)
    reg = _reg(*[("t%02d_push_token" % i, "assisted", "2025-01-01") for i in range(8)])
    summary = sr.audit_summary(audit(reg, today), [], [])
    assert "+3 more" in summary  # 8 overdue → first 5 named, then "+3 more"


# A hand edit can give a row a tier the table lacks, such as the retired weekly tier; the audit must
# read down on it rather than skip it.
RETIRED: dict = as_object(
    yaml_fast.safe_load("""
entries:
  retired_push_token: {tier: auto, last_rotated: '2026-08-01'}
  fresh_push_token: {tier: external, last_rotated: '2026-08-01'}
"""),
    "RETIRED",
)


def _audit_check_args():
    return argparse.Namespace(verdict=False, check=True, extra_down=None, all=False)


def test_audit_check_refuses_a_row_whose_tier_has_no_cadence(capsys):
    tools, _ = build_tools(Fakes(registry=RETIRED, names=sorted(RETIRED["entries"])))
    assert sr.cmd_audit(_audit_check_args(), tools) == 1
    out, err = capsys.readouterr()
    assert "retired_push_token carry a tier with no cadence" in err
    assert "audit: verdict=down" in out
    assert "1 row(s) with no tier cadence: retired_push_token" in out


def test_audit_check_passes_the_same_registry_once_the_row_has_a_known_tier(capsys):
    reg = copy.deepcopy(RETIRED)
    reg["entries"]["retired_push_token"]["tier"] = "assisted"
    tools, _ = build_tools(Fakes(registry=reg, names=sorted(reg["entries"])))
    assert sr.cmd_audit(_audit_check_args(), tools) == 0
    assert "audit: verdict=up" in capsys.readouterr().out


def test_audit_verdict_reads_down_on_a_row_whose_tier_has_no_cadence():
    tools, _ = build_tools(Fakes(registry=RETIRED, names=sorted(RETIRED["entries"])))
    assert sr.cmd_audit(_audit_verdict_args(), tools) == 1


# record: the carry-over


def _record_args(key: str, last_rotated: str):
    return argparse.Namespace(key=key, last_rotated=dt.date.fromisoformat(last_rotated))


def test_record_moves_the_date_backward_and_saves(capsys):
    """An app-side date replaces a fresher one the registry guessed.

    `advance_last_rotated` may only clear an overdue; this must be allowed to create one,
    or a renamed credential keeps the day `sync` added its new name.
    """
    tools, recorded = build_tools(
        Fakes(registry=_plain(("tok", "assisted", "2026-08-01")))
    )
    assert sr.cmd_record(_record_args("tok", "2026-01-15"), tools) == 0
    saved = [c[1][0] for c in recorded if c[0] == "save_registry"]
    assert len(saved) == 1
    assert saved[0]["entries"]["tok"]["last_rotated"] == "2026-01-15"
    assert (
        "record: tok last_rotated 2026-08-01 -> 2026-01-15" in capsys.readouterr().out
    )


def test_record_refuses_a_key_the_registry_lacks(capsys):
    tools, recorded = build_tools(
        Fakes(registry=_plain(("tok", "assisted", "2026-08-01")))
    )
    assert sr.cmd_record(_record_args("other", "2026-01-15"), tools) == 64
    assert "save_registry" not in named_calls(recorded)
    assert "other is not in the registry" in capsys.readouterr().err


def test_record_refuses_a_date_after_today(capsys):
    tools, recorded = build_tools(
        Fakes(registry=_plain(("tok", "assisted", "2026-08-01")))
    )
    assert sr.cmd_record(_record_args("tok", "2026-09-02"), tools) == 64
    assert "save_registry" not in named_calls(recorded)
    assert "after today" in capsys.readouterr().err


# rename: the row follows the secret


def test_rename_moves_the_row_whole_and_the_check_then_passes(capsys):
    reg = _plain(("old_token", "pinned", "2026-05-29"))
    reg["entries"]["old_token"]["source"] = "record"
    row = dict(reg["entries"]["old_token"])
    tools, recorded = build_tools(Fakes(registry=reg, names=["new_token"]))
    assert sr.main(["rename", "old_token", "new_token"], tools) == 0
    saved = [c[1][0] for c in recorded if c[0] == "save_registry"][0]
    assert saved["entries"] == {"new_token": row}
    assert "rename: old_token -> new_token" in capsys.readouterr().out

    check, _ = build_tools(Fakes(registry=saved, names=["new_token"]))
    assert sr.cmd_audit(_audit_check_args(), check) == 0


@pytest.mark.parametrize(
    ("old", "reason"),
    [("gone", "gone is not in the registry"), ("tok", "new_tok already has a row")],
    ids=["no-old-row", "sync-ran-first"],
)
def test_rename_refuses_and_saves_nothing(old, reason, capsys):
    reg = _plain(
        ("tok", "assisted", "2026-08-01"), ("new_tok", "assisted", "2026-09-01")
    )
    tools, recorded = build_tools(Fakes(registry=reg))
    assert sr.main(["rename", old, "new_tok"], tools) == 64
    assert "save_registry" not in named_calls(recorded)
    assert reason in capsys.readouterr().err


# sync, then the pre-commit gate: a removal converges


def test_sync_drops_a_removed_secrets_row_and_the_check_then_passes(capsys):
    reg = _plain(
        ("old_sudo_password", "assisted", "2026-08-01"),
        ("fresh_push_token", "assisted", "2026-08-01"),
    )
    tools, recorded = build_tools(Fakes(registry=reg, names=["fresh_push_token"]))
    assert sr.cmd_sync(argparse.Namespace(), tools) == 0
    saved = [c[1][0] for c in recorded if c[0] == "save_registry"][0]
    assert sorted(saved["entries"]) == ["fresh_push_token"]
    assert "  - old_sudo_password" in capsys.readouterr().out

    check, _ = build_tools(Fakes(registry=saved, names=["fresh_push_token"]))
    assert sr.cmd_audit(_audit_check_args(), check) == 0


def test_audit_check_names_both_repairs_for_a_row_that_names_no_secret(capsys):
    reg = _plain(
        ("unlisted_push_token", "assisted", "2026-08-01"),
        ("fresh_push_token", "assisted", "2026-08-01"),
    )
    tools, _ = build_tools(Fakes(registry=reg, names=["fresh_push_token"]))
    assert sr.cmd_audit(_audit_check_args(), tools) == 1
    err = capsys.readouterr().err
    assert "no secret has the name of registry row unlisted_push_token" in err
    assert "secret_rotation.py sync" in err and "rename <old> <new>" in err


# A rotation git shows and the registry does not hold


ROTATED = [
    ("b", "2026-06-20", "app_api_key", "app_api_key=ENC[old]", "app_api_key=ENC[new]"),
]


def _behind(recorded: str) -> Fakes:
    return Fakes(
        registry=_plain(("app_api_key", "assisted", recorded)),
        names=["app_api_key"],
        history=ROTATED,
    )


def test_sync_writes_the_date_git_shows_and_the_check_then_passes(capsys):
    tools, recorded = build_tools(_behind("2025-10-03"))
    assert sr.cmd_sync(argparse.Namespace(), tools) == 0
    saved = [c[1][0] for c in recorded if c[0] == "save_registry"][0]
    assert saved["entries"]["app_api_key"]["last_rotated"] == "2026-06-20"
    assert "2025-10-03 -> 2026-06-20" in capsys.readouterr().out

    check, _ = build_tools(
        Fakes(registry=saved, names=["app_api_key"], history=ROTATED)
    )
    assert sr.cmd_audit(_audit_check_args(), check) == 0


def test_the_check_refuses_a_row_that_trails_git_and_names_the_repair(capsys):
    tools, recorded = build_tools(_behind("2025-10-03"))
    assert sr.cmd_audit(_audit_check_args(), tools) == 1
    err = capsys.readouterr().err
    assert "app_api_key" in err and "secret_rotation.py sync" in err
    assert "save_registry" not in named_calls(recorded)


def test_the_check_passes_a_rotation_merged_days_after_it_was_recorded():
    tools, _ = build_tools(_behind("2026-06-12"))
    assert sr.cmd_audit(_audit_check_args(), tools) == 0


def test_the_audit_prints_the_due_date_the_registry_gives(capsys):
    """The Secrets page reads the registry alone, so an audit that read git would disagree."""
    tools, _ = build_tools(_behind("2025-10-03"))
    sr.cmd_audit(argparse.Namespace(), tools)
    due = due_date("app_api_key", Entry("assisted", dt.date(2025, 10, 3)))
    assert f"due {due} " in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["sync"], ["audit", "--check"]])
@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ({"shallow": True}, "the clone is shallow"),
        (
            {
                "git_error": subprocess.CalledProcessError(
                    128, "git", stderr="bad object"
                )
            },
            "bad object",
        ),
        (
            {"history": [("a", "2026-01-20", "app_api_key", "other=ENC[x]", "")]},
            "the file of app_api_key holds no key of that name",
        ),
    ],
    ids=["shallow", "git-failed", "unparseable-revision"],
)
def test_a_history_git_cannot_date_fails_and_saves_nothing(
    argv, broken, reason, capsys
):
    tools, recorded = build_tools(replace(_behind("2025-10-03"), **broken))
    assert sr.main(argv, tools) == 1
    err = capsys.readouterr().err
    assert "git cannot date the secrets" in err and reason in err
    assert "save_registry" not in named_calls(recorded)


def test_the_daily_verdict_needs_no_git():
    tools, _ = build_tools(replace(_behind("2026-06-20"), shallow=True))
    assert sr.main(["audit", "--verdict"], tools) == 0
