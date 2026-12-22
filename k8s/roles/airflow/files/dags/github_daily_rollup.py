"""Daily merged PRs, Actions runs and findings issues, from GitHub's REST API.

One run per UTC day, at 02:00, and one at a time, so the catchup spreads its API calls. `load`
replaces the day's rows in `github.counts_daily`; `check` reads them back and fails the run on
a day with no Actions run. Only `load` holds the read-only token, through its
`executor_config`. Every token of one user shares one quota, so `load` waits for the next
window when fewer than `MIN_REMAINING` calls are left.
"""

import os
from datetime import date, timedelta

from homelab_warehouse import github_history as gh
from homelab_warehouse.airflow_dag import daily_rollup, secret_env
from homelab_warehouse.warehouse import TableRows


def rows(day: date) -> TableRows:
    api = gh.GitHub(os.environ["GITHUB_TOKEN"])
    remaining = api.remaining()
    if remaining < gh.MIN_REMAINING:
        raise RuntimeError(
            f"{remaining} GitHub calls left, under {gh.MIN_REMAINING}; retrying later"
        )
    return {gh.COUNTS_TABLE: gh.day_rows(day, api.get)}


daily_rollup(
    "github_daily_rollup",
    cron="0 2 * * *",
    start=date(2026, 10, 20),
    tag="github",
    tables={gh.COUNTS_TABLE: gh.COUNTS_COLUMNS},
    ddl=gh.DDL,
    rows_of=rows,
    problems_of=gh.quality_problems,
    load_config=secret_env("GITHUB_TOKEN", secret="airflow", key="GITHUB_TOKEN"),
    max_active_runs=1,
    retries=6,
    retry_delay=timedelta(minutes=30),
)
