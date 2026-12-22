"""Daily Traefik request counts and CrowdSec detections, from Prometheus.

One run per UTC day. `load` replaces the day's rows in `edge.counts_daily`; `check` reads them
back and fails the run on a negative row, an implausible total, or a day with no Traefik or
bouncer traffic. A day is loaded only once Prometheus holds the day before it, which each
series' baseline is read from.
"""

from datetime import date

from homelab_warehouse import edge_counts as ec
from homelab_warehouse import prom_rollup as pr
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    window = pr.held_window(day, baseline=ec.BASELINE_SPAN)
    counts = []
    for counter in ec.COUNTERS:
        result = pr.fetch_range(
            pr.PROM_URL,
            counter.series,
            window,
            step_s=ec.STEP_S,
            through_midnight=True,
        )
        baselines = pr.baselines_by_series(
            pr.fetch_instant(pr.PROM_URL, ec.baseline_query(counter, window))
        )
        counts += ec.counter_rows(counter, window, result, baselines)
    counts += ec.decision_rows(
        window, pr.fetch_instant(pr.PROM_URL, ec.decisions_query(window))
    )
    return {ec.COUNTS_TABLE: counts}


daily_rollup(
    "edge_daily_rollup",
    cron="55 0 * * *",
    start=date(2026, 10, 25),
    tag="edge",
    tables={ec.COUNTS_TABLE: ec.COUNTS_COLUMNS},
    ddl=ec.DDL,
    rows_of=rows,
    problems_of=ec.quality_problems,
)
