"""Daily Longhorn backup counts and their B2 Class B transactions, from loki-homelab.

One run per UTC day. `load` replaces the day's rows in `longhorn.backup_daily`, one per volume
that backed up, with its claim and backup target from the Longhorn Volume object; `check`
reads them back and fails the run on a day with no backup line. Only `load` runs as
`airflow-longhorn-reader`, the one task identity with a Kubernetes token.
"""

from datetime import date, datetime, timezone

from homelab_warehouse import backup_spend as bs
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import DayNotHeld, TableRows
from kubernetes.client import models as k8s

LONGHORN_READER = {
    "pod_override": k8s.V1Pod(
        spec=k8s.V1PodSpec(
            service_account_name="airflow-longhorn-reader",
            automount_service_account_token=True,
            containers=[k8s.V1Container(name="base")],
        )
    )
}


def rows(day: date) -> TableRows:
    if not bs.in_backfill_window(day, datetime.now(timezone.utc)):
        raise DayNotHeld("loki-homelab no longer holds the whole day")
    lines = bs.fetch_backup_lines(bs.LOKI_URL, day)
    volumes = bs.volumes_by_name(bs.fetch_volumes())
    return {bs.BACKUP_TABLE: bs.backup_rows(day, lines, volumes)}


daily_rollup(
    "backup_spend_rollup",
    cron="5 1 * * *",
    start=date(2026, 10, 20),
    tag="longhorn",
    tables={bs.BACKUP_TABLE: bs.BACKUP_COLUMNS},
    ddl=bs.DDL,
    rows_of=rows,
    problems_of=bs.quality_problems,
    load_config=LONGHORN_READER,
)
