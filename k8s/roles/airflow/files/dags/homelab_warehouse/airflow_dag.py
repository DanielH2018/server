"""The one Airflow shape every daily warehouse rollup has: `load` a UTC day, then `check` it.

A rollup's file passes `daily_rollup` what is its own: when it runs, the tables it fills, the
function that reads a day from its source, and the function that judges the day it wrote. This
is the only module here that imports Airflow.

The dag-processor parses only a file whose text holds both "airflow" and "dag". Importing this
module by name satisfies it.

Typical usage example:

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
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowSkipException
from airflow.timetables.interval import CronDataIntervalTimetable
from kubernetes.client import models as k8s

from .warehouse import DayNotHeld, TableRows, check_day, interval_day, load_day

WAREHOUSE_CONN = "warehouse"
# An `executor_config` for a task that does not fit the pod template's memory limit.
ONE_GIB_MEMORY = {
    "pod_override": k8s.V1Pod(
        spec=k8s.V1PodSpec(
            containers=[
                k8s.V1Container(
                    name="base",
                    resources=k8s.V1ResourceRequirements(limits={"memory": "1Gi"}),
                )
            ]
        )
    )
}


def secret_env(name: str, *, secret: str, key: str) -> dict[str, object]:
    """An `executor_config` that gives one task's pod the env var `name` from a Secret's `key`."""
    source = k8s.V1EnvVarSource(
        secret_key_ref=k8s.V1SecretKeySelector(name=secret, key=key)
    )
    base = k8s.V1Container(
        name="base", env=[k8s.V1EnvVar(name=name, value_from=source)]
    )
    return {"pod_override": k8s.V1Pod(spec=k8s.V1PodSpec(containers=[base]))}


def daily_rollup(
    dag_id: str,
    *,
    cron: str,
    start: date,
    tag: str,
    tables: Mapping[str, Sequence[str]],
    ddl: Iterable[str],
    rows_of: Callable[[date], TableRows],
    problems_of: Callable[..., Sequence[str]],
    load_config: Mapping[str, object] | None = None,
    max_active_runs: int = 4,
    retries: int = 2,
    retry_delay: timedelta = timedelta(minutes=10),
) -> None:
    """Declare the DAG `dag_id`, with one run per UTC day since `start`.

    Args:
      dag_id: The DAG's name. Its run history hangs on it.
      cron: When the run for the day that just ended starts, UTC.
      start: The first day the catchup loads.
      tag: The DAG's tag in the UI, beside `warehouse`.
      tables: Each table's schema-qualified name and its columns, in its rows' order.
      ddl: The statements that create and update `tables`, each safe to run again.
      rows_of: Reads a day from the source and returns each table's rows. It raises
        `DayNotHeld` for a day the source does not wholly hold, which skips the run.
      problems_of: Judges the day read back, as `warehouse.check_day` calls it.
      load_config: `load`'s `executor_config`, for a task that needs a credential of its own.
      max_active_runs: How many days load at once during a catchup.
      retries: How often a failed task is tried again.
      retry_delay: The wait before each retry.
    """

    def connect():
        return PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn()

    @dag(
        dag_id=dag_id,
        schedule=CronDataIntervalTimetable(cron, timezone="UTC"),
        start_date=datetime.combine(start, time(), timezone.utc),
        catchup=True,
        max_active_runs=max_active_runs,
        default_args={"retries": retries, "retry_delay": retry_delay},
        tags=["warehouse", tag],
    )
    def rollup() -> None:
        @task(executor_config=load_config or {})
        def load(data_interval_start: datetime | None = None) -> dict:
            day = interval_day(data_interval_start)
            try:
                rows = rows_of(day)
            except DayNotHeld as reason:
                raise AirflowSkipException(f"{day}: {reason}") from reason
            return {"rows": load_day(connect, day, tables, ddl, rows)}

        @task
        def check(data_interval_start: datetime | None = None) -> None:
            day = interval_day(data_interval_start)
            check_day(connect, dag_id, day, list(tables), problems_of)

        load() >> check()

    rollup()
