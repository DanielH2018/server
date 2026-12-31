"""NFL schedules, rosters, player stats and play-by-play from nflverse, in the sports store.

Runs daily at 11:15 UTC, after nflverse's 10:00 UTC daily rebuild, which follows its 05:30 UTC
rebuild after a night of games. Each run replaces `nfl.game` whole, so next season's schedule
arrives when nflverse publishes it. A scheduled run then reloads the current season and
backfills every season from 1999 (D4) that `nfl.play` lacks, so one run fills an empty store.
To reload chosen seasons, the operator triggers the DAG with `seasons` set to a list such as
`[1999, 2000]`; never a `catchup` from 1999. A season's roster, player and play rows replace
the old ones in one transaction, so a failed download leaves the whole season as it was.
`check` reads each loaded season back and, once all of them pass, records the run's own UTC
day in the warehouse, so the 06:00 UTC freshness ping sees yesterday's record in season and
out.

Both tasks run with a 1Gi memory limit through their `executor_config`. A task pod idles at
about 250 MiB, and reading one season of plays back holds about 250 MiB more, which leaves too
little room under the template's 512Mi.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, Param, dag, task
from homelab_warehouse import nfl_plays as pbp
from homelab_warehouse import nfl_stats as nfl
from homelab_warehouse.airflow_dag import ONE_GIB_MEMORY
from homelab_warehouse.warehouse import (
    check_day,
    ensure_schema,
    replace_partitions,
    replace_tables,
)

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
    tags=["warehouse", "sports"],
)
def nfl_pbp() -> None:
    @task(outlets=[NFL_PLAY], executor_config=ONE_GIB_MEMORY)
    def load(params: dict | None = None) -> list[int]:
        requested = (params or {}).get("seasons") or []
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, nfl.SCHEMA, pbp.DDL)
            conn.commit()
            today = datetime.now(timezone.utc).date()
            seasons = nfl.seasons_to_load(
                requested, nfl.loaded_seasons(conn, pbp.PLAY.name), today
            )
            games = pbp.game_rows(nfl.download(pbp.GAMES_URL), today)
            replace_tables(conn, [(pbp.GAME.name, pbp.GAME.column_names, games)])
            for season in seasons:
                tables = pbp.season_tables(season)
                replace_partitions(
                    conn,
                    "season",
                    season,
                    ((table.name, table.column_names, rows) for table, rows in tables),
                )
        finally:
            conn.close()
        return seasons

    @task(executor_config=ONE_GIB_MEMORY)
    def check(seasons: list[int]) -> None:
        check_day(
            PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
            "nfl_pbp",
            datetime.now(timezone.utc).date(),
            [table.name for table in pbp.TABLES],
            pbp.quality_problems,
            partitions=("season", seasons),
            record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
        )

    check(load())


nfl_pbp()
