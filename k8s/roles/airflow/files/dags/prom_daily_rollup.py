"""Daily UPS energy and CPU package temperature, rolled up from Prometheus into the warehouse.

One run per UTC day. `load` replaces the day's rows in `prom.ups_energy_daily` and
`prom.cpu_temp_daily`; `check` reads them back and fails the run on a missing key, an
hour-long gap or a value out of bounds. A day Prometheus no longer wholly holds is skipped, so
catchup reaches back only as far as the source still holds.
"""

from datetime import date

from homelab_warehouse import prom_rollup as pr
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    window = pr.held_window(day)
    load = pr.fetch_range(pr.PROM_URL, pr.UPS_LOAD_QUERY, window)
    nominal = pr.fetch_range(pr.PROM_URL, pr.UPS_NOMINAL_QUERY, window)
    temps = pr.fetch_range(pr.PROM_URL, pr.CPU_TEMP_QUERY, window)
    return {
        pr.UPS_TABLE: pr.ups_energy_rows(window, load, nominal),
        pr.TEMP_TABLE: pr.cpu_temp_rows(window, temps),
    }


daily_rollup(
    "prom_daily_rollup",
    cron="0 0 * * *",
    start=date(2026, 10, 20),
    tag="prometheus",
    tables={pr.UPS_TABLE: pr.UPS_COLUMNS, pr.TEMP_TABLE: pr.TEMP_COLUMNS},
    ddl=pr.DDL,
    rows_of=rows,
    problems_of=pr.quality_problems,
)
