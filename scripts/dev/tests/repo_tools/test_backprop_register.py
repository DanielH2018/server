import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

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


def test_a_fixed_finding_that_only_mentions_the_alert_is_no_evidence_about_it():
    passing = Issue(
        8252, "wg-easy's ExtraProbeFailed flaps with FooDown", "fixed", "2026-11-14"
    )
    after = [NOW - DAY * i for i in range(5)]
    assert register.decide(_gap(starts=after), [passing]).kind == "open"


def test_a_ruling_whose_title_names_the_service_silences_an_alert_its_body_names():
    ruling = Issue(
        8234, "daniel-pi runs saturated: load at 4.7 times", "not planned", "2026-11-23"
    )
    action = register.decide(_gap(service="daniel-pi"), [ruling])
    assert (action.kind, action.issue) == ("skip", ruling)


def test_a_touch_hands_findings_the_gaps_detail_to_refresh_the_body():
    sent = {}

    def fake(*args, repo=None):
        sent["args"] = args
        sent["body"] = Path(args[args.index("--body-file") + 1]).read_text()
        return subprocess.CompletedProcess(args, 0, "#7 touched\n", "")

    gap = replace(_gap(), detail="6 episodes since 2026-12-04")
    open_ = Issue(7, "FooDown fired often", "open", None)
    assert (
        register.write(register.Action("touch", gap, open_), findings=fake)
        == "svc/FooDown: #7 touched"
    )
    assert sent["args"][:2] == ("touch", "7")
    assert sent["body"].startswith("6 episodes since 2026-12-04\n")
