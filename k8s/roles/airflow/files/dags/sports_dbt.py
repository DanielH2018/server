"""Builds the sports marts with dbt after the nightly NFL and baseball loads, in the sports store.

A run starts once `nfl_player_week`, `nfl_pbp` and both of `baseball_history`'s loads have
loaded since the last one, so it follows their 11:00, 11:15 and 10:30 UTC runs. dbt builds
every model at once, so a run before the baseball tables exist would fail the NFL marts too. `build` runs `dbt build`: the staging views, the mart
tables and every dbt test, in one invocation, so a failed test fails the task. dbt is only in
the `sports` image, so `build` runs there through its `executor_config`, which reads the
image's ref from `SPORTS_IMAGE`. `check` then reads the current season's team weeks back and
records the run's UTC day in the warehouse.
"""

import os
import subprocess
from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, dag, task
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse import sports_marts as marts
from homelab_warehouse.warehouse import check_day
from kubernetes.client import models as k8s

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
# The URIs `nfl_pbp`, `nfl_player_week` and `baseball_history` name as their loads' outlets.
NFL_PLAY = Asset("sports://nfl/play")
NFL_PLAYER_WEEK = Asset("sports://nfl/player_week")
LAHMAN = Asset("sports://lahman")
REGISTER = Asset("sports://chadwick/people")
# Unset only while the image build parses the DAGs.
ON_SPORTS_IMAGE = {
    "pod_override": k8s.V1Pod(
        spec=k8s.V1PodSpec(
            containers=[
                k8s.V1Container(
                    name="base",
                    image=os.environ.get("SPORTS_IMAGE"),
                    resources=k8s.V1ResourceRequirements(limits={"memory": "1Gi"}),
                )
            ]
        )
    )
}


@dag(
    dag_id="sports_dbt",
    schedule=NFL_PLAY & NFL_PLAYER_WEEK & LAHMAN & REGISTER,
    start_date=datetime(2026, 12, 19, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=15)},
    tags=["sports"],
)
def sports_dbt() -> None:
    @task(executor_config=ON_SPORTS_IMAGE)
    def build() -> None:
        conn = PostgresHook.get_connection(SPORTS_CONN)
        profile = marts.profile_env(
            conn.host, conn.port, conn.login, conn.password, conn.schema
        )
        subprocess.run(marts.BUILD, env={**os.environ, **profile}, check=True)

    @task
    def check() -> None:
        day = datetime.now(timezone.utc).date()
        check_day(
            PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
            "sports_dbt",
            day,
            [marts.TEAM_WEEK],
            marts.quality_problems,
            partition=("season", nfl.current_season(day)),
            record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
        )

    build() >> check()


sports_dbt()
