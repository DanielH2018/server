"""The Home Assistant rollup's transform and quality check, against a recorded day.

`fixtures/ha-2026-11-18.json` is `/api/history/period` for five of `SENSORS` over 2026-11-18
UTC, with `minimal_response` and `no_attributes`, as `fetch_history` asks for it.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dags.homelab_warehouse import ha_rollup as ha
from lib import yaml_fast
from lib.json_types import as_list, as_object_list

DAY = date(2026, 11, 18)
FIXTURES = Path(__file__).parent / "fixtures"
RECORDED = (
    "sensor.aqara_fp300_temperature",
    "sensor.outdoor_pm2_5",
    "sensor.behind_bed_power",
    "sensor.air_purifier_energy",
    "sensor.behind_bed_energy",
)
HA_FILES = Path(__file__).parents[2] / "home-assistant/files"
AIRGRADIENT = tuple(
    sensor.entity_id
    for sensor in ha.SENSORS
    if sensor.entity_id.startswith("sensor.bedroom_airgradient_one_")
)


def sensors(*entity_ids: str) -> list[ha.Sensor]:
    by_id = {sensor.entity_id: sensor for sensor in ha.SENSORS}
    return [by_id[entity_id] for entity_id in entity_ids]


def recorded_rows() -> dict[str, dict]:
    history = json.loads((FIXTURES / "ha-2026-11-18.json").read_text())
    rows = ha.sensor_rows(DAY, history, sensors(*RECORDED))
    return {row[1]: dict(zip(ha.SENSOR_COLUMNS, row, strict=True)) for row in rows}


def state(value: str, at: str) -> dict:
    return {"entity_id": "sensor.x", "state": value, "last_changed": at}


def test_a_recorded_day_yields_a_row_per_sensor_and_passes_the_check():
    rows = recorded_rows()

    assert set(rows) == set(RECORDED)
    plug_power, plug_energy = (
        rows["sensor.behind_bed_power"],
        rows["sensor.behind_bed_energy"],
    )
    # A 17.3 W mean over 24 hours is 0.416 kWh, which the plug's own counter agrees with.
    assert plug_power["avg"] == 17.4398
    assert plug_energy["increase"] == 0.41
    # 16 s unavailable, and one stretch of 2335 s in which none of these five sensors changed.
    assert plug_power["unavailable_s"] == 2351
    assert ha.quality_problems(DAY, list(rows.values()), sensors(*RECORDED)) == []


def test_the_mean_is_weighted_by_how_long_each_value_held():
    states = [
        state("10", "2026-11-18T00:00:00+00:00"),
        state("30", "2026-11-18T18:00:00+00:00"),
    ]

    row = ha.sensor_row(ha.Sensor("sensor.x", (0.0, 100.0)), DAY, states)

    assert row is not None
    assert row[3:6] == (10.0, 15.0, 30.0)


def test_unavailable_time_is_counted_and_a_reset_counter_counts_up_from_zero():
    states = [
        state("5", "2026-11-18T00:00:00+00:00"),
        state("7", "2026-11-18T06:00:00+00:00"),
        state("unavailable", "2026-11-18T07:00:00+00:00"),
        state("1", "2026-11-18T08:00:00+00:00"),
        state("2", "2026-11-18T12:00:00+00:00"),
    ]

    row = ha.sensor_row(ha.Sensor("sensor.x", ha.KWH, total=True), DAY, states)

    assert row is not None
    assert row[6] == 4.0
    assert row[8] == 3600


def test_a_stretch_in_which_no_sensor_changed_is_missing_time_for_every_sensor():
    def at(entity_id: str, minute: int, value: str) -> dict:
        changed = ha.day_start(DAY) + timedelta(minutes=minute)
        return {
            "entity_id": entity_id,
            "state": value,
            "last_changed": changed.isoformat(),
        }

    # Nothing changes from 10:00 to 15:00. `steady` never changes at all.
    steady = [at("sensor.steady", 0, "5")]
    busy = [
        at("sensor.busy", minute, "100" if minute == 600 else "10")
        for minute in range(0, 24 * 60, 20)
        if not 600 < minute < 900
    ]
    declared = [
        ha.Sensor(name, (0.0, 200.0)) for name in ("sensor.steady", "sensor.busy")
    ]

    rows = ha.sensor_rows(DAY, [steady, busy], declared)

    assert [(row[1], row[4], row[8]) for row in rows] == [
        ("sensor.steady", 5.0, 5 * 3600),
        ("sensor.busy", 10.0, 5 * 3600),
    ]


def test_a_missing_sensor_a_long_outage_and_a_value_out_of_bounds_each_fail_the_check():
    rows = recorded_rows()
    del rows["sensor.outdoor_pm2_5"]
    rows["sensor.behind_bed_power"]["unavailable_s"] = 5 * 3600
    rows["sensor.aqara_fp300_temperature"]["max"] = 140.0

    assert ha.quality_problems(DAY, list(rows.values()), sensors(*RECORDED)) == [
        f"{DAY}: sensor.aqara_fp300_temperature "
        f"{rows['sensor.aqara_fp300_temperature']['min']}-140.0 outside [30.0, 110.0]",
        f"{DAY}: no row for sensor.outdoor_pm2_5, so it was unavailable all day",
        f"{DAY}: sensor.behind_bed_power was unavailable for 300 minutes",
    ]


def full_day() -> dict[str, dict[str, Any]]:
    """A day every declared sensor reported for in full, by entity."""
    return {
        sensor.entity_id: {
            "entity_id": sensor.entity_id,
            "min": sensor.bounds[0],
            "max": sensor.bounds[0],
            "increase": 0.0 if sensor.total else None,
            "unavailable_s": 0,
        }
        for sensor in ha.SENSORS
    }


def test_a_day_with_every_sensor_off_fails():
    assert ha.quality_problems(DAY, [])


def test_an_airgradient_value_out_of_bounds_fails_even_on_a_day_it_was_off():
    rows = full_day()
    co2 = "sensor.bedroom_airgradient_one_carbon_dioxide"
    for name in AIRGRADIENT:
        rows[name]["unavailable_s"] = 10 * 3600
    rows[co2]["max"] = 20000.0

    assert ha.quality_problems(DAY, list(rows.values())) == [
        f"{DAY}: {co2} 300.0-20000.0 outside [300.0, 10000.0]"
    ]


def test_home_assistant_alerts_on_every_detector_that_excuses_an_outage():
    text = (HA_FILES / "automations/alerts.yaml").read_text()
    alerts = as_object_list(yaml_fast.safe_load(text), "alerts.yaml")
    (alert,) = [a for a in alerts if a["id"] == "bedroom_sensor_offline_alert"]
    triggers = as_object_list(alert["trigger"], "trigger")
    (offline,) = [t for t in triggers if t["id"] == "offline"]
    named = {s.offline_detector for s in ha.SENSORS if s.offline_detector}

    assert named == {ha.AIRGRADIENT_OFFLINE, ha.FP300_OFFLINE}
    assert named <= set(as_list(offline["entity_id"], "entity_id"))


def test_a_day_is_loaded_only_once_complete_and_while_the_recorder_holds_all_of_it():
    now = datetime(2026, 11, 19, 23, 0, tzinfo=timezone.utc)

    assert ha.in_backfill_window(date(2026, 11, 18), now)
    assert ha.in_backfill_window(date(2026, 11, 13), now)
    assert not ha.in_backfill_window(date(2026, 11, 12), now)
    assert not ha.in_backfill_window(date(2026, 11, 19), now)


def test_the_backfill_window_matches_the_recorders_purge_setting():
    configured = re.search(
        r"^\s*purge_keep_days:\s*(\d+)",
        (HA_FILES / "configuration.yaml").read_text(),
        re.M,
    )

    assert configured is not None
    assert int(configured.group(1)) == ha.HA_KEEP_DAYS
