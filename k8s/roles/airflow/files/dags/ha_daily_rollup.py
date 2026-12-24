"""Daily Home Assistant sensor history: air quality, temperatures and plug power and energy.

One run per UTC day. `load` replaces the day's rows in `ha.sensor_daily`, one per declared
sensor; `check` reads them back and fails the run on a value out of bounds, or on a missing
sensor or a long outage, unless every sensor of a device Home Assistant alerts on is out. The
recorder keeps seven days, so a day older than that is skipped, and an outage of the DAG longer
than that loses days for good.
"""

import os
from datetime import date, datetime, timezone

from homelab_warehouse import ha_rollup as ha
from homelab_warehouse.airflow_dag import daily_rollup, secret_env
from homelab_warehouse.warehouse import DayNotHeld, TableRows


def rows(day: date) -> TableRows:
    if not ha.in_backfill_window(day, datetime.now(timezone.utc)):
        raise DayNotHeld(f"the recorder keeps only {ha.HA_KEEP_DAYS} days")
    sensors = [sensor.entity_id for sensor in ha.SENSORS]
    history = ha.fetch_history(ha.HA_URL, os.environ["HA_TOKEN"], day, sensors)
    return {ha.SENSOR_TABLE: ha.sensor_rows(day, history)}


daily_rollup(
    "ha_daily_rollup",
    cron="30 0 * * *",
    start=date(2026, 11, 12),
    tag="home-assistant",
    tables={ha.SENSOR_TABLE: ha.SENSOR_COLUMNS},
    ddl=ha.DDL,
    rows_of=rows,
    problems_of=ha.quality_problems,
    load_config=secret_env("HA_TOKEN", secret="airflow", key="HA_TOKEN"),
)
