"""NFL player-week stats from nflverse, one season replaced per load, in the sports store.

Runs daily at 11:00 UTC, after nflverse's 10:00 UTC daily rebuild, which follows its 05:30 UTC
rebuild after a night of games. A scheduled run reloads the current season and backfills
every season from 1999 that the store lacks. To reload chosen seasons, the
operator triggers the DAG with `seasons` set to a list such as `[1999, 2000]`; never a
`catchup` from 1999. `check` reads each loaded season back and records the run's own UTC day
in the warehouse, so the 06:00 UTC freshness ping sees yesterday's record in season and out.
`drop_warehouse_copy` then drops the warehouse's `nfl` schema, the copy slice 1 loaded there,
once the store holds every season; until then it logs the seasons the store lacks.
"""

import logging
from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, Param, dag, task
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_partitions

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
NFL_PLAYER_WEEK = Asset("sports://nfl/player_week")

log = logging.getLogger(__name__)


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
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, nfl.SCHEMA, nfl.DDL)
            conn.commit()
            seasons = nfl.seasons_to_load(
                requested,
                nfl.loaded_seasons(conn, nfl.TABLE),
                datetime.now(timezone.utc).date(),
            )
            for season in seasons:
                rows = nfl.player_rows(season, nfl.download(nfl.season_url(season)))
                table = (nfl.TABLE, nfl.COLUMNS, rows)
                replace_partitions(conn, "season", season, [table])
        finally:
            conn.close()
        return seasons

    @task
    def check(seasons: list[int]) -> None:
        day = datetime.now(timezone.utc).date()
        for season in seasons:
            check_day(
                PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
                "nfl_player_week",
                day,
                [nfl.TABLE],
                nfl.quality_problems,
                partition=("season", season),
                record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
            )

    @task
    def drop_warehouse_copy() -> None:
        store = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            missing = nfl.missing_seasons(
                nfl.loaded_seasons(store, nfl.TABLE), datetime.now(timezone.utc).date()
            )
        finally:
            store.close()
        if missing:
            log.warning(
                "kept the warehouse's %s schema: the store lacks seasons %s",
                nfl.SCHEMA,
                missing,
            )
            return
        warehouse = PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn()
        try:
            with warehouse.cursor() as cursor:
                cursor.execute(f"DROP SCHEMA IF EXISTS {nfl.SCHEMA} CASCADE")
            warehouse.commit()
        finally:
            warehouse.close()

    check(load()) >> drop_warehouse_copy()


nfl_player_week()
