from datetime import UTC, datetime

from dev.backprop_lib import triage_signal

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()


def test_an_alert_falling_unrouted_at_its_budget_is_a_gap_cited_at_the_route_table():
    budget = triage_signal.FALL_BUDGET
    gaps = triage_signal.find_gaps(
        {("RegistryGc", ""): budget}, NOW, triage_signal.routes_cite()
    )
    assert [(g.name, g.scope, g.count) for g in gaps] == [
        ("RegistryGc", "no service", budget)
    ]
    assert (gaps[0].cite or "").startswith(f"{triage_signal.PINS}:")


def test_an_alert_falling_unrouted_under_its_budget_is_not_a_gap():
    falls = {("RegistryGc", "sonarr"): triage_signal.FALL_BUDGET - 1}
    assert triage_signal.find_gaps(falls, NOW) == []
