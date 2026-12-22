"""Daily Claude Code spend, tokens, sessions, active time and output, from Prometheus.

One run per UTC day. `load` replaces the day's rows in `claude.usage_daily`, summed by node,
entrypoint, model and type; `check` reads them back and fails the run on a negative row, an
implausible total, or spend and tokens that disagree. A day is loaded only once Prometheus
holds the eight days before it, which each session's baseline is read from.
"""

from datetime import date

from homelab_warehouse import claude_usage as cu
from homelab_warehouse import prom_rollup as pr
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    window = pr.held_window(day, baseline=cu.BASELINE_SPAN)
    usage = []
    for metric in cu.METRICS:
        result = pr.fetch_range(
            pr.PROM_URL,
            cu.usage_query(metric, window),
            window,
            step_s=cu.STEP_S,
            through_midnight=True,
        )
        baselines = pr.baselines_by_series(
            pr.fetch_instant(pr.PROM_URL, cu.baseline_query(metric, window))
        )
        usage += cu.usage_rows(metric, window, result, baselines)
    return {cu.USAGE_TABLE: usage}


daily_rollup(
    "claude_usage_rollup",
    cron="45 0 * * *",
    start=date(2026, 10, 20),
    tag="claude-code",
    tables={cu.USAGE_TABLE: cu.USAGE_COLUMNS},
    ddl=cu.DDL,
    rows_of=rows,
    problems_of=cu.quality_problems,
)
