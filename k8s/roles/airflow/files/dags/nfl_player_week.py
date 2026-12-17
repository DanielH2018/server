"""NFL player-week stats from nflverse, one season replaced per load.

Runs daily at 11:00 UTC, after nflverse's 10:00 UTC daily rebuild, which follows its 05:30 UTC
rebuild after a night of games. A scheduled run reloads the current season. To backfill, the
operator triggers the DAG with `seasons` set to a list such as `[1999, 2000]`; never a
`catchup` from 1999. `check` reads each loaded season back and records the run's own UTC day,
so the 06:00 UTC freshness ping sees yesterday's record in season and out.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, Param, dag, task
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_partition

WAREHOUSE_CONN = "warehouse"
NFL_PLAYER_WEEK = Asset("warehouse://nfl/player_week")


@dag(
    dag_id="nfl_player_week",
    schedule="0 11 * * *",
    start_date=datetime(2026, 12, 17, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 3, "retry_delay": timedelta(minutes=30)},
    params={"seasons": Param([], type="array", items={"type": "integer"})},
    tags=["warehouse", "sports"],
)
def nfl_player_week() -> None:
    @task(outlets=[NFL_PLAYER_WEEK])
    def load(params: dict | None = None) -> list[int]:
        requested = (params or {}).get("seasons") or []
        seasons = nfl.seasons_to_load(requested, datetime.now(timezone.utc).date())
        conn = PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, nfl.SCHEMA, nfl.DDL)
            conn.commit()
            for season in seasons:
                rows = nfl.player_rows(season, nfl.download(season))
                replace_partition(conn, nfl.TABLE, "season", season, nfl.COLUMNS, rows)
        finally:
            conn.close()
        return seasons

    @task
    def check(seasons: list[int]) -> None:
        day = datetime.now(timezone.utc).date()
        for season in seasons:
            check_day(
                PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
                "nfl_player_week",
                day,
                [nfl.TABLE],
                nfl.quality_problems,
                partition=("season", season),
            )

    check(load())


nfl_player_week()
