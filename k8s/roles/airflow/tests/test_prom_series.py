"""The `series_daily` rollups and their check, against a recorded day.

`fixtures/prom-<day>-<metric>.json` are each `ROLLUPS` query's `result` list for one day UTC,
recorded from the live Prometheus: 2026-11-17, or the day `RECORDED_ON` names for a metric
added later. The Pi carries the name it took on 2026-12-27. The two volume fixtures keep two
claims of the 41 the day held, and the GPU one keeps daniel-box, the one host with an amdgpu card.
"""

import copy
import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from dags.homelab_warehouse import prom_rollup as pr
from dags.homelab_warehouse import prom_series as ps

DAY = date(2026, 11, 17)
FIXTURES = Path(__file__).parent / "fixtures"
BY_METRIC = {rollup.metric: rollup for rollup in ps.ROLLUPS}
RECORDED_ON: dict[str, date] = dict.fromkeys(
    ("speed_download_bps", "speed_upload_bps", "speed_ping_ms", "ups_load_w"),
    date(2026, 12, 29),
)


def recorded(metric: str) -> list[dict]:
    name = metric.replace("_", "-")
    day = RECORDED_ON.get(metric, DAY)
    return json.loads((FIXTURES / f"prom-{day}-{name}.json").read_text())


def rows_for(metric: str, result: list[dict] | None = None) -> list[dict]:
    rollup = BY_METRIC[metric]
    window = pr.DayWindow.for_day(RECORDED_ON.get(metric, DAY))
    rows = ps.series_rows(
        rollup, window, result if result is not None else recorded(metric)
    )
    return [dict(zip(ps.SERIES_COLUMNS, row, strict=True)) for row in rows]


def recorded_day() -> list[dict]:
    return [row for rollup in ps.ROLLUPS for row in rows_for(rollup.metric)]


def check(rows: list[dict], *metrics: str) -> list[str]:
    return ps.series_problems(DAY, rows, [BY_METRIC[m] for m in metrics])


def test_a_recorded_day_keys_each_metric_as_its_rollup_says():
    keys = {}
    for row in recorded_day():
        keys.setdefault(row["metric"], set()).add(row["key"])

    assert keys["node_load5"] == {"daniel-box", "daniel-server", "daniel-pi0"}
    assert keys["gpu_busy_pct"] == {"daniel-box"}
    assert keys["ups_battery_runtime_s"] == {"nut-exporter.homelab.svc:9199"}
    assert keys["volume_used_bytes"] == {
        "homelab/authelia-config",
        "observability/prometheus-data",
    }


def test_a_recorded_day_passes_the_check_once_the_volume_floor_is_met():
    rows = recorded_day()
    without_volumes = [r for r in ps.ROLLUPS if not r.metric.startswith("volume_")]

    assert ps.series_problems(DAY, rows, without_volumes) == []
    assert check(rows, "volume_used_bytes") == [
        f"{DAY}: volume_used_bytes has 2 rows, fewer than 20"
    ]


def test_a_host_missing_from_a_keyed_metric_fails_the_check():
    rows = [r for r in rows_for("node_mem_used_pct") if r["key"] != "daniel-pi0"]

    assert check(rows, "node_mem_used_pct") == [
        f"{DAY}: node_mem_used_pct has no row for daniel-pi0"
    ]


def test_an_hour_gap_in_an_expected_key_is_logged_and_passes(caplog):
    load = copy.deepcopy(recorded("node_load5"))
    load[0]["values"] = load[0]["values"][:300] + load[0]["values"][360:]
    gappy = load[0]["metric"]["instance"]

    assert check(rows_for("node_load5", load), "node_load5") == []
    assert caplog.messages == [f"{DAY}: node_load5 {gappy} has a 60-minute gap"]


def test_a_days_ups_energy_is_its_mean_watts_over_24_hours():
    (row,) = rows_for("ups_load_w")

    assert row["key"] == "nut-exporter.homelab.svc:9199"
    assert row["min"] <= row["avg"] <= row["max"]
    assert 0 < row["avg"] * 24 / 1000 <= 900 * 24 / 1000


def test_the_older_tables_rows_are_copied_once_and_their_missing_columns_are_null():
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH DATABASE ':memory:' AS prom")
    create, _alter, *history = ps.SERIES_DDL
    make_old, copies = history[:2], history[2:]
    for statement in (create, *make_old):
        db.execute(statement)
    db.execute(
        "INSERT INTO prom.cpu_temp_daily VALUES ('2026-11-01', 'daniel-box', 40, 80, 70, 1440, 0)"
    )
    db.execute(
        "INSERT INTO prom.ups_energy_daily VALUES ('2026-11-01', 'nut', 4.8, 22.2, 900, 1400, 60)"
    )

    for statement in (*copies, *copies):
        db.execute(statement)

    assert db.execute(
        'SELECT metric, key, "min", avg, "max", p95, samples, max_gap_s'
        " FROM prom.series_daily ORDER BY metric"
    ).fetchall() == [
        ("cpu_temp_c", "daniel-box", 40, None, 80, 70, 1440, 0),
        ("ups_load_w", "nut", None, pytest.approx(200.0), None, None, 1400, 60),
    ]
    db.close()


def test_a_host_that_joins_mid_day_passes_the_check():
    load = copy.deepcopy(recorded("node_load5"))
    joined = copy.deepcopy(load[0])
    joined["metric"]["instance"] = "daniel-pi5"
    joined["values"] = joined["values"][1188:]
    rows = rows_for("node_load5", [*load, joined])

    assert "daniel-pi5" in {row["key"] for row in rows}
    assert check(rows, "node_load5") == []


def test_a_day_with_the_speed_test_app_down_passes_the_check():
    assert check([], "speed_download_bps", "speed_upload_bps", "speed_ping_ms") == []


def test_a_value_out_of_bounds_fails_the_check():
    rows = rows_for("ups_battery_charge_pct")
    rows[0]["max"] = 101.0

    assert check(rows, "ups_battery_charge_pct") == [
        f"{DAY}: ups_battery_charge_pct nut-exporter.homelab.svc:9199 "
        f"{rows[0]['min']}-101.0 outside [0.0, 100.0]"
    ]
