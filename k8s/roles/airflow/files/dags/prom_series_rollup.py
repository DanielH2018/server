"""Daily host, UPS, volume and speed-test figures, rolled up from Prometheus into the warehouse.

One run per UTC day. `load` replaces the day's rows in `prom.series_daily`, one per metric
and key; `check` reads them back and fails the run on a missing key or a value out of bounds,
as each metric's `Rollup` defines them, and logs a gap. A day Prometheus no longer wholly holds
is skipped, so catchup reaches back only as far as the source still holds.
"""

from datetime import date

from homelab_warehouse import prom_rollup as pr
from homelab_warehouse import prom_series as ps
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    window = pr.held_window(day)
    series = []
    for rollup in ps.ROLLUPS:
        result = pr.fetch_range(pr.PROM_URL, rollup.query, window)
        series += ps.series_rows(rollup, window, result)
    return {ps.SERIES_TABLE: series}


daily_rollup(
    "prom_series_rollup",
    cron="15 0 * * *",
    start=date(2026, 10, 20),
    tag="prometheus",
    tables={ps.SERIES_TABLE: ps.SERIES_COLUMNS},
    ddl=ps.SERIES_DDL,
    rows_of=rows,
    problems_of=ps.series_problems,
)
