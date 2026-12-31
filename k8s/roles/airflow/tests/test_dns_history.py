"""The DNS rollup's rows and check, over pihole-exporter's recorded series."""

import json
from datetime import date
from pathlib import Path

import pytest
from dags.homelab_warehouse import dns_history as dh
from dags.homelab_warehouse import prom_rollup as pr
from dags.homelab_warehouse.warehouse import DayNotHeld

DAY = date(2026, 12, 29)
WINDOW = pr.DayWindow.for_day(DAY)
FIXTURE = Path(__file__).parent / "fixtures/dns-2026-12-29.json"


def recorded() -> dict[str, list[dict]]:
    return json.loads(FIXTURE.read_text())


def rows_of(answers: dict[str, list[dict]]) -> list[tuple]:
    by_query = {
        dh.day_query(series, WINDOW): result for series, result in answers.items()
    }
    return dh.day_rows(WINDOW, by_query.__getitem__)


def as_dicts(rows):
    return [dict(zip(dh.COUNTS_COLUMNS, row, strict=True)) for row in rows]


def test_a_day_gives_each_instances_totals_and_clients():
    rows = rows_of(recorded())

    by_key = {(r[1], r[2], r[3]): (r[4], r[5]) for r in rows}
    assert by_key[("pihole", "total", "queries")] == ("", 41334)
    assert by_key[("pihole-2", "total", "queries")] == ("", 40479)
    clients = [r for r in rows if r[2] == "client"]
    assert {r[1] for r in clients} == {"pihole", "pihole-2"}
    assert any(r[4] for r in clients)
    assert dh.quality_problems(DAY, as_dicts(rows)) == []


def test_a_day_that_counted_more_clients_than_it_listed_is_not_loaded():
    answers = recorded()
    for result in answers["pihole_unique_clients"]:
        result["value"][1] = "12"

    with pytest.raises(DayNotHeld, match=r"listed 8 of pihole.*12 clients"):
        rows_of(answers)


def test_an_address_renamed_within_the_read_gives_one_client_row():
    answers = recorded()
    answers["pihole_unique_clients"] = []
    client = {"hostname": "pihole.homelab.svc.cluster.local", "source": "10.0.0.9"}
    answers["pihole_top_sources"] = [
        {"metric": client, "value": [0, "210"]},
        {"metric": {**client, "source_name": "tv.lan"}, "value": [0, "214"]},
    ]

    rows = [r[3:] for r in rows_of(answers) if r[2] == "client"]

    assert rows == [("10.0.0.9", "tv.lan", 214)]


def test_a_missing_instance_or_overcounted_clients_fail_the_check():
    rows = [r for r in as_dicts(rows_of(recorded())) if r["instance"] == "pihole"]
    clients = sum(r["n"] for r in rows if r["kind"] == "client")
    over = {"instance": "pihole", "kind": "client", "key": "x", "label": ""}

    a_little = rows + [{**over, "n": 41334 - clients + 400}]
    far = rows + [{**over, "n": 41334 - clients + 900}]

    absent = f"{DAY}: pihole-2 answered 0 queries, under 1000"
    assert dh.quality_problems(DAY, a_little) == [absent]
    assert dh.quality_problems(DAY, far) == [
        f"{DAY}: pihole's clients sum to 42234, over its 41334 queries",
        absent,
    ]
