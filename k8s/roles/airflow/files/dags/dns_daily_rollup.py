"""Daily DNS query counts per Pi-hole instance, client and domain, from FTL's database.

One run per UTC day. `load` replaces the day's rows in `dns.counts_daily` for both instances;
`check` reads them back and fails the run on an instance that answered almost nothing or whose
clients add up to more than its total. Only `load` holds the Pi-hole admin password, read
from `pihole-env` through its `executor_config`, because Pi-hole has no read-only credential.
"""

import os
from datetime import date, datetime, timezone

from homelab_warehouse import dns_history as dh
from homelab_warehouse.airflow_dag import daily_rollup, secret_env
from homelab_warehouse.warehouse import DayNotHeld, TableRows


def rows(day: date) -> TableRows:
    if not dh.in_backfill_window(day, datetime.now(timezone.utc)):
        raise DayNotHeld("Pi-hole no longer holds the whole day")
    counts = []
    for instance, url in dh.INSTANCES.items():
        with dh.PiholeSession(url, os.environ["PIHOLE_PASSWORD"]) as pihole:
            counts += dh.instance_rows(day, instance, pihole.get)
    return {dh.COUNTS_TABLE: counts}


daily_rollup(
    "dns_daily_rollup",
    cron="25 1 * * *",
    start=date(2026, 8, 20),
    tag="dns",
    tables={dh.COUNTS_TABLE: dh.COUNTS_COLUMNS},
    ddl=dh.DDL,
    rows_of=rows,
    problems_of=dh.quality_problems,
    load_config=secret_env(
        "PIHOLE_PASSWORD", secret="pihole-env", key="FTLCONF_webserver_api_password"
    ),
)
