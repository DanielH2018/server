"""Daily SMART readings per drive, from Prometheus.

One run per UTC day. `load` replaces the day's rows in `smart.attribute_daily` with each
drive's first reading of the day; `check` reads them back and fails the run on a missing drive
or attribute, or a temperature out of bounds. A day before the exporter's first, or one
Prometheus no longer wholly holds, is skipped, so clearing its run keeps the rows it has.
"""

from datetime import date

from homelab_warehouse import prom_rollup as pr
from homelab_warehouse import smart_history as sh
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    sh.require_exporter_day(day)
    window = pr.held_window(day)
    result = pr.fetch_range(pr.PROM_URL, sh.READINGS_QUERY, window, step_s=sh.STEP_S)
    return {sh.SMART_TABLE: sh.smart_rows(window, result)}


daily_rollup(
    "smart_daily_rollup",
    cron="15 1 * * *",
    start=date(2026, 7, 1),
    tag="smart",
    tables={sh.SMART_TABLE: sh.SMART_COLUMNS},
    ddl=sh.DDL,
    rows_of=rows,
    problems_of=sh.quality_problems,
)
