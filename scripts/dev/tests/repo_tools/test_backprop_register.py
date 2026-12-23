import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from _backprop_fakes import FakeFindings

from dev import backprop
from dev.backprop_lib import register
from dev.backprop_lib.register import Gap, Issue

NOW = datetime(2026, 12, 2, tzinfo=UTC).timestamp()
DAY = 86400.0


def _gap(starts=(NOW - DAY,), budget=5, service="svc"):
    return Gap("FooDown", service, " recurs", tuple(starts), budget, "low", "")


def test_the_title_carries_no_count_so_the_fingerprint_is_stable_across_runs():
    assert _gap(starts=(1.0,) * 5).title == _gap(starts=(1.0,) * 9).title


def test_a_finding_about_the_same_alert_on_another_service_does_not_match():
    gap = _gap(service="daniel-box")
    assert not register.names_subject("FooDown (daniel-pi) fires and clears", gap)
    assert register.names_subject("FooDown (daniel-box) fires and clears", gap)
    assert register.names_subject("FooDown fired 60 times in a week", gap)


@pytest.mark.parametrize(
    ("issues", "kind"),
    [
        ([], "open"),
        ([Issue(1, "FooDown fired often", "open", None)], "touch"),
        ([Issue(1, "FooDown fired often", "not planned", "2026-11-01")], "skip"),
        ([Issue(1, "BarDown fired often", "open", None)], "open"),
    ],
    ids=["no-finding", "open-finding", "ruled-finding", "other-alert"],
)
def test_decide_follows_the_register(issues, kind):
    assert register.decide(_gap(), issues).kind == kind


def test_a_fixed_finding_is_a_regression_when_the_episodes_after_its_close_reach_the_budget():
    closed = Issue(1, "FooDown fired often", "fixed", "2026-11-25")
    after = [NOW - DAY * i for i in range(5)]
    action = register.decide(_gap(starts=after), [closed])
    assert (action.kind, action.issue) == ("regression", closed)


def test_a_fixed_finding_held_when_the_episodes_after_the_close_day_stay_under_budget():
    closed = Issue(1, "FooDown fired often", "fixed", "2026-11-25")
    close_day = datetime(2026, 11, 25, 12, tzinfo=UTC).timestamp()
    starts = [NOW - DAY, *[close_day] * 6]
    assert register.decide(_gap(starts=starts), [closed]).kind == "held"


def test_a_touch_hands_findings_the_gaps_detail_to_refresh_the_body():
    sent = {}

    def fake(*args, repo=None):
        sent["args"] = args
        sent["body"] = Path(args[args.index("--body-file") + 1]).read_text()
        return subprocess.CompletedProcess(args, 0, "#7 touched\n", "")

    gap = replace(_gap(), detail="6 episodes since 2026-12-04")
    open_ = Issue(7, "FooDown fired often", "open", None)
    assert (
        register.write(register.Action("touch", gap, open_), findings=fake).line
        == "svc/FooDown: #7 touched"
    )
    assert sent["args"][:2] == ("touch", "7")
    assert sent["body"].startswith("6 episodes since 2026-12-04\n")


def _filed(code, stdout="", stderr=""):
    """A signal's runner that files one new gap through a `findings.py` that exits `code`."""

    def fake(*args, repo=None):
        return subprocess.CompletedProcess(args, code, stdout, stderr)

    def runner(budget, now):
        action = register.Action("open", _gap())
        done = [register.write(action, findings=fake)]
        return register.Outcome("alerts", [_gap()], [action], done=done)

    return runner


def _unread(budget, now):
    raise register.Unread("findings.py history FooDown: HTTP 502")


@pytest.mark.parametrize(
    ("proc", "exit_code", "line"),
    [
        ((0, "#9 created  url\n"), 0, "svc/FooDown: #9 created  url"),
        (
            (1, "", "HTTP 403"),
            1,
            "svc/FooDown: open failed: HTTP 403",
        ),
        (
            (3, "#9 refuted: closed on 2026-11-01; not reopened\n"),
            0,
            "svc/FooDown: open refused: #9 refuted: closed on 2026-11-01; not reopened",
        ),
    ],
    ids=["written", "failed", "ruled-on"],
)
def test_a_run_exits_1_only_when_a_write_failed(
    monkeypatch, capsys, proc, exit_code, line
):
    monkeypatch.setitem(backprop.SIGNALS, "alerts", (_filed(*proc), "gap(s)"))
    assert backprop.main(["alerts", "--file-findings"]) == exit_code
    assert capsys.readouterr().out.splitlines()[-1] == line


def test_a_failed_write_outranks_an_unread_source_in_the_exit_code(monkeypatch):
    for name in backprop.SIGNALS:
        monkeypatch.setitem(backprop.SIGNALS, name, (_unread, "gap(s)"))
    monkeypatch.setitem(
        backprop.SIGNALS, "alerts", (_filed(1, "", "HTTP 403"), "gap(s)")
    )
    assert backprop.main(["all", "--file-findings"]) == 1


def _named(name):
    return replace(_gap(), name=name)


def test_a_new_gap_is_filed_ahead_of_open_findings_ranked_above_it():
    names = ("ADown", "BDown", "CDown")
    findings = FakeFindings(
        {n: [Issue(i, f"{n} fires", "open", None)] for i, n in enumerate(names, 1)}
    )
    gaps = [_named(n) for n in (*names, "NewDown")]
    budget = register.Budget(writes=3, file=True)
    out = register.settle("alerts", gaps, budget, findings)
    assert findings.writes == [
        ("open", "NewDown (svc) recurs"),
        ("touch", "1"),
        ("touch", "2"),
    ]
    head = register.report(out, "gap(s)").splitlines()[0]
    assert head.endswith("; 1 past the write limit")


def test_a_failed_lookup_stops_a_signal_before_it_writes():
    findings = FakeFindings({"BDown": None})
    budget = register.Budget(writes=3, file=True)
    with pytest.raises(register.Unread):
        register.settle("alerts", [_named("ADown"), _named("BDown")], budget, findings)
    assert findings.writes == []


def test_a_full_search_page_skips_a_gap_that_one_hit_fewer_opens():
    page = [
        Issue(n, "BarDown fired often", "fixed", "2026-11-01")
        for n in range(register.SEARCH_LIMIT)
    ]
    cut_off = register.decide(_gap(), page)
    assert cut_off.kind == "skip" and "cut off" in cut_off.reason
    assert register.decide(_gap(), page[1:]).kind == "open"
