"""The SMART rollup's choice of reading and its check, against a recorded midnight.

`fixtures/smart-2026-12-25.json` is `READINGS_QUERY`'s `result` list from 23:45 UTC on
2026-12-24 to 00:30 on 2026-12-25, recorded from the live Prometheus with the serial numbers
replaced. `SCRUTINY` is what Scrutiny's own collector read from the same drives at 00:00:01,
and it filed those readings under 2026-12-25.
"""

import copy
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from dags.homelab_warehouse import smart_history as sh
from dags.homelab_warehouse.prom_rollup import DayWindow
from dags.homelab_warehouse.warehouse import DayNotHeld

RESULT = json.loads(
    (Path(__file__).parent / "fixtures/smart-2026-12-25.json").read_text()
)
DAY = date(2026, 12, 25)
CRUCIAL = "boxdrive0001"
HYNIX = "serverdrive0002"
MODELS = {CRUCIAL: "CT1000E100SSD8", HYNIX: "SHPP41-500GM"}
SCRUTINY = {
    CRUCIAL: {
        "available_spare": 100,
        "critical_warning": 0,
        "data_units_read": 67_173_439,
        "data_units_written": 87_433_510,
        "media_errors": 0,
        "num_err_log_entries": 0,
        "percentage_used": 5,
        "power_cycles": 651,
        "power_on_hours": 3574,
        "temp": 41,
        "temperature": 41,
    },
    HYNIX: {
        "available_spare": 100,
        "critical_warning": 0,
        "data_units_read": 79_011_433,
        "data_units_written": 142_966_046,
        "media_errors": 0,
        "num_err_log_entries": 0,
        "percentage_used": 9,
        "power_cycles": 176,
        "power_on_hours": 33_939,
        "temp": 47,
        "temperature": 47,
    },
}
# What moves between the exporter's last poll before midnight and Scrutiny's read after it.
TOLERANCE = {
    "data_units_read": 10_000,
    "data_units_written": 10_000,
    "temp": 5,
    "temperature": 5,
}


def rows_on(day: date, result: list[dict] = RESULT) -> list[dict]:
    rows = sh.smart_rows(DayWindow.for_day(day), result)
    return [dict(zip(sh.SMART_COLUMNS, row, strict=True)) for row in rows]


def test_the_midnight_reading_continues_scrutinys_series():
    rows = rows_on(DAY)

    assert {row["wwn"]: row["model"] for row in rows} == MODELS
    assert {row["day"] for row in rows} == {DAY}
    found = {(row["wwn"], row["attribute"]): row["value"] for row in rows}
    expected = {
        (wwn, name): pytest.approx(value, abs=TOLERANCE.get(name, 0))
        for wwn, values in SCRUTINY.items()
        for name, value in values.items()
    }
    assert found == expected


def test_a_host_with_no_reading_stops_the_load():
    box = [s for s in RESULT if s["metric"]["instance"] == "daniel-box"]

    with pytest.raises(RuntimeError, match="no drive reading from daniel-server"):
        rows_on(DAY, box)


def test_a_day_before_the_exporter_is_refused():
    sh.require_exporter_day(sh.FIRST_DAY)
    with pytest.raises(DayNotHeld, match="since 2026-12-25"):
        sh.require_exporter_day(sh.FIRST_DAY - timedelta(days=1))


def test_the_recorded_day_passes_the_check():
    assert sh.quality_problems(DAY, rows_on(DAY)) == []


def test_a_missing_drive_fails_the_check():
    rows = [row for row in rows_on(DAY) if row["wwn"] != CRUCIAL]

    assert sh.quality_problems(DAY, rows) == [f"{DAY}: readings for 1 drives, not 2"]


def test_a_missing_attribute_fails_the_check():
    rows = [
        row
        for row in rows_on(DAY)
        if (row["wwn"], row["attribute"]) != (HYNIX, "data_units_written")
    ]

    assert sh.quality_problems(DAY, rows) == [
        f"{DAY}: {HYNIX} has no data_units_written"
    ]


def test_a_temperature_out_of_bounds_fails_the_check():
    result = copy.deepcopy(RESULT)
    for series in result:
        if series["metric"]["attribute"] == "temp":
            series["values"] = [[at, "120"] for at, _ in series["values"]]

    assert sh.quality_problems(DAY, rows_on(DAY, result)) == [
        f"{DAY}: {CRUCIAL} read 120.0 C",
        f"{DAY}: {HYNIX} read 120.0 C",
    ]
