"""NFL play-by-play, schedules and season rosters from nflverse, one season per load, in the sports store.

Runs daily at 11:15 UTC, after `nfl_player_week`: nflverse rebuilds play-by-play beside the
player stats it derives them from, and the schedule file after each game day. A scheduled run
reloads the current season and backfills the newest seasons from 1999 (D4) that `nfl.play`
lacks, a few per night, so an empty store fills itself. To reload chosen seasons, the operator
triggers the DAG with `seasons` set to a list such as `[1999, 2000]`. `check` reads each
loaded season back and records the run's own UTC day in the warehouse.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, Param, dag, task
from homelab_warehouse import nfl_plays as pbp
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_partition

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
NFL_PLAY = Asset("sports://nfl/play")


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
    @task(outlets=[NFL_PLAY])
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
                loads = (
                    (pbp.GAME, pbp.game_rows(season, games)),
                    (pbp.ROSTER, pbp.roster_rows(nfl.download(pbp.roster_url(season)))),
                    (pbp.PLAY, pbp.play_rows(nfl.download(pbp.play_url(season)))),
                )
                for table, rows in loads:
                    replace_partition(
                        conn, table.name, "season", season, table.column_names, rows
                    )
        finally:
            conn.close()
        return seasons

    @task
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
