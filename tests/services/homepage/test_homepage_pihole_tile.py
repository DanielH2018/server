"""The Pi-hole tile counts both Pi-holes.

Each Pi-hole counts only the lookups it answered, so a query that selects one of them, or
leaves the `hostname` label unsummed, shows about half the total and looks correct.

Run: uv run pytest tests/services/homepage/test_homepage_pihole_tile.py
"""

import re

from _homepage_config import tiles

BOTH_PIHOLES = re.compile(r"sum\(pihole_[a-z_]+\)")


def partial_queries(widget: dict) -> list[str]:
    """The widget's queries that do not sum one bare metric over every Pi-hole."""
    return [
        m["query"] for m in widget["metrics"] if not BOTH_PIHOLES.fullmatch(m["query"])
    ]


def test_each_count_sums_both_piholes():
    (widget,) = [body["widget"] for name, body in tiles() if name == "Pihole"]
    assert {m["label"] for m in widget["metrics"]} == {"Queries", "Blocked"}
    assert partial_queries(widget) == []


def test_a_query_for_one_pihole_is_flagged():
    one = 'sum(pihole_dns_queries_today{hostname="pihole"})'
    unsummed = "pihole_dns_queries_today"
    widget = {"metrics": [{"query": one}, {"query": unsummed}]}
    assert partial_queries(widget) == [one, unsummed]
