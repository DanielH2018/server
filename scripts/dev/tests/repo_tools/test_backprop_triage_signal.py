from datetime import UTC, datetime

from dev.backprop_lib import register, triage_signal

NOW = datetime(2026, 12, 6, tzinfo=UTC).timestamp()
DAY = 86400.0


def _falls(n: int, newest: float = NOW) -> tuple[float, ...]:
    return tuple(newest - 3600 * i for i in range(n))


def test_an_alert_falling_unrouted_at_its_budget_is_a_gap_cited_at_the_route_table():
    budget = triage_signal.FALL_BUDGET
    gaps = triage_signal.find_gaps(
        {("RegistryGc", ""): _falls(budget)}, NOW, triage_signal.routes_cite()
    )
    assert [(g.name, g.scope, g.count) for g in gaps] == [
        ("RegistryGc", "no service", budget)
    ]
    assert (gaps[0].cite or "").startswith(f"{triage_signal.PINS}:")


def test_an_alert_falling_unrouted_under_its_budget_is_not_a_gap():
    falls = {("RegistryGc", "sonarr"): _falls(triage_signal.FALL_BUDGET - 1)}
    assert triage_signal.find_gaps(falls, NOW) == []


def test_a_route_fixed_mid_window_holds_when_every_fall_came_before_the_fix():
    samples = [(NOW - 6 * DAY, 0.0), (NOW - 5 * DAY, 3.0), (NOW, 3.0)]
    falls = {("RegistryGc", ""): triage_signal.fall_times(samples)}
    (gap,) = triage_signal.find_gaps(falls, NOW)
    closed = datetime.fromtimestamp(NOW - 4 * DAY, UTC).strftime("%Y-%m-%d")
    title = f"RegistryGc (no service){register.TITLE_SUFFIXES['triage']}"
    action = register.decide(gap, [register.Issue(1, title, "fixed", closed)])
    assert action.kind == "held"
