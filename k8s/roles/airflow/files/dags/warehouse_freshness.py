"""Each morning, page through Healthchecks.io when a warehouse DAG did not pass yesterday.

Runs at 06:00 UTC, after every load and check is due. A stale DAG fails the try, and only the
last try pages, 15 minutes later, inside the check's one-hour grace. Only this DAG's task holds
the Healthchecks.io ping key, through its `executor_config`, from the `airflow` Secret.
"""

import os
from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import dag, get_current_context, task
from homelab_warehouse import freshness as fr
from homelab_warehouse.airflow_dag import WAREHOUSE_CONN, secret_env

HC_PING_KEY = secret_env("HC_PING_KEY", secret="airflow", key="HC_PING_KEY")


@dag(
    dag_id="warehouse_freshness",
    schedule=fr.HC_SCHEDULE,
    start_date=datetime(2026, 11, 20, tzinfo=timezone.utc),
    catchup=False,
    default_args={"retries": 3, "retry_delay": timedelta(minutes=5)},
    tags=["warehouse"],
)
def warehouse_freshness() -> None:
    @task(executor_config=HC_PING_KEY)
    def report() -> list[str]:
        conn = PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn()
        try:
            newest = fr.newest_checked_days(conn)
        finally:
            conn.close()
        stale = fr.stale_dags(newest, datetime.now(timezone.utc).date())
        ti = get_current_context()["ti"]
        fr.report(
            os.environ["HC_PING_KEY"],
            stale,
            try_number=ti.try_number,
            max_tries=ti.max_tries,
        )
        return stale

    report()


warehouse_freshness()
