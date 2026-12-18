"""The Lahman baseball database and the Chadwick register, each replaced whole per load, in the sports store.

Runs daily at 10:30 UTC, before the NFL loads. SABR publishes Lahman once a winter and Chadwick
updates the register about weekly, so most runs reload the same rows; a daily run is what lets
the freshness ping see yesterday's record. `load_lahman` replaces the people, team, batting
and pitching tables in one transaction, and `load_register` replaces `chadwick.people` in
another, so a failed download leaves the old snapshot whole. `check` reads the teams, the
people and the register back and records the run's own UTC day in the warehouse.

Each task runs with a 1Gi memory limit through its `executor_config`. A task pod idles at about
250 MiB, and the register's 139k rows or the check's read-back hold about 250 MiB more.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, dag, task
from homelab_warehouse import baseball_sources as history
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_tables
from kubernetes.client import models as k8s

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
LAHMAN = Asset("sports://lahman")
REGISTER = Asset("sports://chadwick/people")
ONE_GIB = {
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


@dag(
    dag_id="baseball_history",
    schedule="30 10 * * *",
    start_date=datetime(2026, 12, 19, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 3, "retry_delay": timedelta(minutes=30)},
    tags=["sports"],
)
def baseball_history() -> None:
    @task(outlets=[LAHMAN], executor_config=ONE_GIB)
    def load_lahman() -> None:
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, "lahman", history.LAHMAN_DDL)
            conn.commit()
            replace_tables(
                conn,
                (
                    (table.name, table.column_names, rows)
                    for table, rows in history.lahman_tables(nfl.download)
                ),
            )
        finally:
            conn.close()

    @task(outlets=[REGISTER], executor_config=ONE_GIB)
    def load_register() -> None:
        register = history.REGISTER
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, "chadwick", register.ddl)
            conn.commit()
            rows = history.register_rows(
                nfl.download(url) for url in history.REGISTER_URLS
            )
            replace_tables(conn, [(register.name, register.column_names, rows)])
        finally:
            conn.close()

    @task(executor_config=ONE_GIB)
    def check() -> None:
        check_day(
            PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
            "baseball_history",
            datetime.now(timezone.utc).date(),
            [history.TEAMS.name, history.PEOPLE.name, history.REGISTER.name],
            history.quality_problems,
            record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
            whole_tables=True,
        )

    [load_lahman(), load_register()] >> check()


baseball_history()
