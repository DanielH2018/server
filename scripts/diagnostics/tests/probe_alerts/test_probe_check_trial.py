"""`probe.py check-trial`: the shadow check rules against the per-check rules, from `ALERTS`."""

import json

import pytest

from diagnostics.probe_lib import check_trial, subcommands
from lib import observability
from lib.json_types import JsonObject
from lib.exit_codes import (
    PROBE_FAILED,
    PROBE_NOT_APPLICABLE,
    PROBE_OK,
    PROBE_UNREADABLE,
)

STEP = 60
NOW = 1_800_000_000.0
BOX = "daniel-box"


def _range(minutes, **labels):
    return {
        "metric": labels,
        "values": [[NOW - 86400 + m * STEP, "1"] for m in minutes],
    }


def _alert(name, minutes, check="disk-health", origin=BOX):
    return _range(minutes, alertname=name, check=check, origin=origin)


LISTED = [_range(range(100, 1440), origin=BOX)]
EXPECTED: list[JsonObject] = [
    {"metric": {"check": "disk-health", "origin": BOX}},
    {
        "metric": {
            "check": "systemd-units",
            "origin": BOX,
            "own_rule": "SystemdUnitsFailed",
        }
    },
]


def _compare(*firing):
    return check_trial.compare(list(firing), LISTED, EXPECTED, STEP)


def test_two_sides_that_fire_together_agree():
    trial = _compare(
        _alert("DiskHealthFailed", range(200, 230)),
        _alert("CheckFailed", range(201, 230)),
        _alert("HostCheckOverdue", range(300, 320)),
        _alert("CheckNotReporting", range(298, 320)),
    )
    assert [row.subject.kind for row in trial.rows] == ["failed", "silent"]
    assert not any(row.differs for row in trial.rows)


@pytest.mark.parametrize(
    ("name", "old_only", "new_only"),
    [("DiskHealthNotReporting", 1800, 0), ("CheckNotReporting", 0, 1800)],
)
def test_a_side_that_fires_alone_differs(name, old_only, new_only):
    [row] = _compare(_alert(name, range(200, 230))).rows
    assert (row.old_only_s, row.new_only_s) == (old_only, new_only)
    assert row.differs


@pytest.mark.parametrize("name", ["DiskHealthFailed", "CheckFailed"])
@pytest.mark.parametrize("shared", [(), range(500, 530)])
def test_a_short_episode_on_one_side_alone_differs(name, shared):
    trial = _compare(
        _alert(name, [*range(200, 203), *shared]),
        *[_alert(n, shared) for n in ("DiskHealthFailed", "CheckFailed") if n != name],
    )
    assert [row.differs for row in trial.rows] == [True]


def test_a_shared_episode_that_lasts_longer_on_one_side_differs():
    trial = _compare(
        _alert("DiskHealthFailed", range(200, 230)),
        _alert("CheckFailed", range(200, 215)),
    )
    assert [row.differs for row in trial.rows] == [True]


def test_a_failure_never_stands_in_for_a_silent_check():
    trial = _compare(
        _alert("DiskHealthFailed", range(200, 230)),
        _alert("CheckNotReporting", range(200, 230)),
    )
    assert [row.differs for row in trial.rows] == [True, True]


def test_what_the_new_rules_never_judge_is_no_difference():
    trial = _compare(
        _alert("DiskHealthFailed", range(0, 100)),
        _alert("SystemdUnitsFailed", range(200, 230), check="systemd-units"),
        _alert(
            "ClaudeTriagePollNotReporting", range(200, 230), check="claude-triage-poll"
        ),
    )
    assert trial.rows == []
    assert trial.unlisted == [f"{BOX}/claude-triage-poll ClaudeTriagePollNotReporting"]


def _client(firing, listed=LISTED, expected=EXPECTED):
    def fetch(url, resolve=None, **kwargs):
        if "ALERTS" in url:
            result = firing
        elif "query_range" in url:
            result = listed
        else:
            result = expected
        if isinstance(result, observability.Unreadable):
            raise result
        return json.dumps({"status": "success", "data": {"result": result}})

    return observability.Client(fetch=fetch)


def _run(client, *args):
    ns = subcommands.build_parser().parse_args(["check-trial", "--days", "1", *args])
    return check_trial.run_check_trial(ns, now=NOW, client=client)


def test_the_exit_code_and_the_rows_name_the_difference(capsys):
    differing = _client([_alert("DiskHealthFailed", range(200, 230))])
    assert _run(differing) == PROBE_FAILED
    out = capsys.readouterr().out
    assert out.startswith("2 checks listed; 1 fired, 1 differ")
    assert f"{BOX}/disk-health failed: old 30m, new 0m, old alone 30m" in out
    assert _run(_client([])) == PROBE_OK
    assert "0 fired, 0 differ" in capsys.readouterr().out


def test_an_unread_history_or_a_missing_list_is_never_agreement(capsys):
    assert _run(_client(observability.Unreadable("curl: (7)"))) == PROBE_UNREADABLE
    assert _run(_client([], [], [])) == PROBE_NOT_APPLICABLE
    assert "0 differ" not in capsys.readouterr().out
