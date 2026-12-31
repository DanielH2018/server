"""Daily DNS query counts per Pi-hole instance and client, from Prometheus.

One run per UTC day. `load` replaces the day's rows in `dns.counts_daily` for both instances;
`check` reads them back and fails the run on an instance that answered almost nothing or whose
clients add up to more than its total.
"""

from datetime import date
from functools import partial

from homelab_warehouse import dns_history as dh
from homelab_warehouse import prom_rollup as pr
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    window = pr.held_window(day)
    return {
        dh.COUNTS_TABLE: dh.day_rows(window, partial(pr.fetch_instant, pr.PROM_URL))
    }


daily_rollup(
    "dns_daily_rollup",
    cron="25 1 * * *",
    start=date(2026, 8, 20),
    tag="dns",
    tables={dh.COUNTS_TABLE: dh.COUNTS_COLUMNS},
    ddl=dh.DDL,
    rows_of=rows,
    problems_of=dh.quality_problems,
)
