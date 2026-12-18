"""NFL play-by-play, schedules and season rosters from nflverse, one season per load, in the sports store.

Runs daily at 11:15 UTC, after `nfl_player_week`: nflverse rebuilds play-by-play beside the
player stats it derives them from, and the schedule file after each game day. A scheduled run
reloads the current season and backfills the newest seasons from 1999 (D4) that `nfl.play`
lacks, a few per night, so an empty store fills itself. To reload chosen seasons, the operator
triggers the DAG with `seasons` set to a list such as `[1999, 2000]`. A season's game,
roster and play rows replace the old ones in one transaction, so a failed download leaves the
whole season as it was. `check` reads each loaded season back and records the run's own UTC
day in the warehouse.

Both tasks run with a 1Gi memory limit through their `executor_config`. A task pod idles at
about 250 MiB, and reading one season of plays back holds about 250 MiB more, which leaves too
little room under the template's 512Mi.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, Param, dag, task
from homelab_warehouse import nfl_plays as pbp
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_partitions
from kubernetes.client import models as k8s

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
NFL_PLAY = Asset("sports://nfl/play")
ONE_SEASON_OF_PLAYS = {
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
    dag_id="nfl_pbp",
    schedule="15 11 * * *",
    start_date=datetime(2026, 12, 18, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 3, "retry_delay": timedelta(minutes=30)},
    params={"seasons": Param([], type="array", items={"type": "integer"})},
    tags=["sports"],
)
def nfl_pbp() -> None:
    @task(outlets=[NFL_PLAY], executor_config=ONE_SEASON_OF_PLAYS)
    def load(params: dict | None = None) -> list[int]:
        requested = (params or {}).get("seasons") or []
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, nfl.SCHEMA, pbp.DDL)
            conn.commit()
            seasons = nfl.seasons_to_load(
                requested,
                nfl.loaded_seasons(conn, pbp.PLAY.name),
                datetime.now(timezone.utc).date(),
            )
            games = nfl.download(pbp.GAMES_URL)
            for season in seasons:
                tables = pbp.season_tables(season, games)
                replace_partitions(
                    conn,
                    "season",
                    season,
                    ((table.name, table.column_names, rows) for table, rows in tables),
                )
        finally:
            conn.close()
        return seasons

    @task(executor_config=ONE_SEASON_OF_PLAYS)
    def check(seasons: list[int]) -> None:
        day = datetime.now(timezone.utc).date()
        for season in seasons:
            check_day(
                PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
                "nfl_pbp",
                day,
                [table.name for table in pbp.TABLES],
                pbp.quality_problems,
                partition=("season", season),
                record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
            )

    check(load())


nfl_pbp()
