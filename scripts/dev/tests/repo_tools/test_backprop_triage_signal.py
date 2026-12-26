from datetime import UTC, datetime

from dev.backprop_lib import triage_signal

NOW = datetime(2026, 12, 6, tzinfo=UTC).timestamp()


def _falls(n: int) -> tuple[float, ...]:
    return tuple(NOW - 3600 * i for i in range(n))


def test_an_alert_falling_unrouted_at_its_budget_is_a_gap_cited_at_the_route_table():
    budget = triage_signal.FALL_BUDGET
    falls = _falls(budget)
    [gap] = triage_signal.find_gaps(
        {("RegistryGc", ""): falls}, NOW, triage_signal.routes_cite()
    )
    assert (gap.name, gap.scope, gap.count) == ("RegistryGc", "no service", budget)
    assert gap.starts == falls, "a fix is judged on when each fall came"
    assert (gap.cite or "").startswith(f"{triage_signal.PINS}:")


def test_an_alert_falling_unrouted_under_its_budget_is_not_a_gap():
    falls = {("RegistryGc", "sonarr"): _falls(triage_signal.FALL_BUDGET - 1)}
    assert triage_signal.find_gaps(falls, NOW) == []
