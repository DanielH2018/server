"""Pre-game NFL win probabilities for every loaded season, refit nightly in the sports store.

Runs once `nfl_pbp` has loaded, so it follows that DAG's 11:15 UTC run every day, in season and
out. `predict` reads every game of every season `nfl.play` holds, fits one model per season on
the seasons before it, and replaces `nfl_model.predictions` whole in one transaction.
`homelab_warehouse/win_probability.py` holds the model. `check` reads the table back and
records the run's UTC day in the warehouse. The model is small enough for the stdlib, so both
tasks run on the Airflow image.
"""

from datetime import datetime, timedelta, timezone

from airflow.providers.postgres.hooks.postgres import PostgresHook
from airflow.sdk import Asset, dag, task
from homelab_warehouse import win_probability as wp
from homelab_warehouse.warehouse import check_day, ensure_schema, replace_tables

SPORTS_CONN = "sports"
WAREHOUSE_CONN = "warehouse"
# The URI `nfl_pbp` names as its load's outlet.
NFL_PLAY = Asset("sports://nfl/play")


@dag(
    dag_id="nfl_win_probability",
    schedule=NFL_PLAY,
    start_date=datetime(2026, 12, 19, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=15)},
    tags=["sports"],
)
def nfl_win_probability() -> None:
    @task
    def predict() -> None:
        conn = PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn()
        try:
            with conn.cursor() as cursor:
                ensure_schema(cursor, wp.SCHEMA, wp.DDL)
            conn.commit()
            rows = [
                prediction.row for prediction in wp.predictions(wp.read_games(conn))
            ]
            replace_tables(conn, [(wp.TABLE, wp.COLUMNS, rows)])
        finally:
            conn.close()

    @task
    def check() -> None:
        check_day(
            PostgresHook(postgres_conn_id=SPORTS_CONN).get_conn,
            "nfl_win_probability",
            datetime.now(timezone.utc).date(),
            [wp.TABLE],
            wp.quality_problems,
            record_in=PostgresHook(postgres_conn_id=WAREHOUSE_CONN).get_conn,
            whole_tables=True,
        )

    predict() >> check()


nfl_win_probability()
