"""`load_day`, `check_day` and what they call, against sqlite, which shares the DB-API semantics they rely on."""

import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from dags.homelab_warehouse.warehouse import (
    CHECK_DDL,
    check_day,
    ensure_schema,
    interval_day,
    load_day,
    read_partition,
    record_check,
    replace_partitions,
    replace_tables,
)

COLUMNS = ("day", "host", "max_c")
NOV_17 = date(2026, 11, 17)
NOV_18 = date(2026, 11, 18)
ROLES = Path(__file__).parents[2]
INIT_SCRIPTS = (
    ROLES / "airflow/files/postgres-init/10-warehouse.sh",
    ROLES / "sports-db/files/postgres-init/10-sports.sh",
)


@pytest.fixture
def conn():
    sqlite3.register_adapter(date, date.isoformat)
    sqlite3.register_converter("date", lambda raw: date.fromisoformat(raw.decode()))
    db = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES)
    db.create_function("current_database", 0, lambda: "warehouse")
    db.execute(
        "CREATE TABLE temps (day date NOT NULL, host text NOT NULL, max_c real NOT NULL, PRIMARY KEY (day, host))"
    )
    yield db
    db.close()


def rows(conn) -> list[tuple]:
    return conn.execute(
        "SELECT day, host, max_c FROM temps ORDER BY day, host"
    ).fetchall()


def replace(conn, day, day_rows):
    return replace_partitions(
        conn, "day", day, [("temps", COLUMNS, day_rows)], placeholder="?"
    )


def test_rerunning_a_day_replaces_its_rows_and_leaves_other_days_alone(conn):
    replace(
        conn, NOV_17, [(NOV_17, "daniel-box", 70.0), (NOV_17, "daniel-server", 61.0)]
    )
    replace(conn, NOV_18, [(NOV_18, "daniel-box", 72.0)])

    inserted = replace(conn, NOV_17, [(NOV_17, "daniel-box", 71.5)])

    assert inserted == 1
    assert rows(conn) == [(NOV_17, "daniel-box", 71.5), (NOV_18, "daniel-box", 72.0)]


def test_a_failed_insert_keeps_the_day_it_was_replacing(conn):
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])

    with pytest.raises(sqlite3.IntegrityError):
        replace(
            conn, NOV_17, [(NOV_17, "daniel-box", 1.0), (NOV_17, "daniel-box", 2.0)]
        )

    assert rows(conn) == [(NOV_17, "daniel-box", 70.0)]


def test_a_row_for_another_day_is_refused_before_anything_is_written(conn):
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])

    with pytest.raises(
        ValueError, match="a row for 2026-11-18 in the 2026-11-17 partition"
    ):
        replace(conn, NOV_17, [(NOV_18, "daniel-box", 72.0)])

    assert rows(conn) == [(NOV_17, "daniel-box", 70.0)]


def test_a_failure_in_one_table_keeps_every_tables_old_partition(conn):
    conn.execute("CREATE TABLE fans (day date NOT NULL, rpm integer NOT NULL)")
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])
    conn.execute("INSERT INTO fans VALUES (?, 900)", (NOV_17,))
    conn.commit()

    with pytest.raises(ValueError, match="fans: a row for 2026-11-18"):
        replace_partitions(
            conn,
            "day",
            NOV_17,
            [
                ("temps", COLUMNS, [(NOV_17, "daniel-box", 99.0)]),
                ("fans", ("day", "rpm"), [(NOV_18, 1200)]),
            ],
            placeholder="?",
        )

    assert rows(conn) == [(NOV_17, "daniel-box", 70.0)]
    assert conn.execute("SELECT day, rpm FROM fans").fetchall() == [(NOV_17, 900)]


def test_replacing_whole_tables_swaps_every_row_of_each(conn):
    conn.execute("CREATE TABLE fans (day date NOT NULL, rpm integer NOT NULL)")
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])
    replace(conn, NOV_18, [(NOV_18, "daniel-box", 72.0)])

    inserted = replace_tables(
        conn,
        [
            ("temps", COLUMNS, [(NOV_18, "daniel-server", 61.0)]),
            ("fans", ("day", "rpm"), [(NOV_17, 900), (NOV_18, 1200)]),
        ],
        placeholder="?",
    )

    assert inserted == 3
    assert rows(conn) == [(NOV_18, "daniel-server", 61.0)]
    assert conn.execute("SELECT count(*) FROM fans").fetchone() == (2,)


def test_a_failure_in_one_whole_table_keeps_every_tables_old_rows(conn):
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])

    with pytest.raises(sqlite3.OperationalError, match="no such table: fans"):
        replace_tables(
            conn,
            [
                ("temps", COLUMNS, [(NOV_18, "daniel-server", 61.0)]),
                ("fans", ("day", "rpm"), [(NOV_18, 1200)]),
            ],
            placeholder="?",
        )

    assert rows(conn) == [(NOV_17, "daniel-box", 70.0)]


def test_a_day_reads_back_as_one_dict_per_row_keyed_by_column(conn):
    replace(conn, NOV_17, [(NOV_17, "daniel-box", 70.0)])
    replace(conn, NOV_18, [(NOV_18, "daniel-box", 72.0)])

    assert read_partition(conn, "temps", "day", NOV_17, placeholder="?") == [
        {"day": NOV_17, "host": "daniel-box", "max_c": 70.0}
    ]


class Borrowed:
    """The fixture's connection, which `check_day` may close and open again."""

    def __init__(self, db):
        self.db = db
        self.opened = 0

    def __call__(self):
        self.opened += 1
        return self

    def __getattr__(self, name):
        return getattr(self.db, name)

    def cursor(self):
        return WithoutPostgresOnly(self.db.cursor())

    def close(self):
        pass


class WithoutPostgresOnly:
    """A SQLite cursor that skips the statements of `ensure_schema` SQLite has no form of."""

    SKIPPED = ("SELECT pg_advisory_xact_lock", "CREATE SCHEMA", "GRANT ")

    def __init__(self, cursor):
        self.cursor = cursor

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def execute(self, sql, *params):
        if not sql.startswith(self.SKIPPED):
            self.cursor.execute(sql, *params)


PROM_TABLES = {
    "prom.cpu": ("day", "host", "max_c"),
    "prom.fans": ("day", "rpm"),
}
PROM_DDL = (
    "CREATE TABLE IF NOT EXISTS prom.cpu (day date, host text, max_c real)",
    "CREATE TABLE IF NOT EXISTS prom.fans (day date, rpm integer)",
)


def test_a_load_creates_its_tables_and_a_rerun_replaces_the_day_in_each(conn):
    conn.execute("ATTACH DATABASE ':memory:' AS prom")
    connect = Borrowed(conn)

    for max_c in (70.0, 71.5):
        inserted = load_day(
            connect,
            NOV_17,
            PROM_TABLES,
            PROM_DDL,
            {
                "prom.fans": [(NOV_17, 900)],
                "prom.cpu": [(NOV_17, "daniel-box", max_c)],
            },
            placeholder="?",
        )

    assert inserted == 2
    assert conn.execute("SELECT * FROM prom.cpu").fetchall() == [
        (NOV_17, "daniel-box", 71.5)
    ]
    assert conn.execute("SELECT * FROM prom.fans").fetchall() == [(NOV_17, 900)]


def test_a_load_that_leaves_out_a_table_opens_no_connection(conn):
    connect = Borrowed(conn)

    with pytest.raises(KeyError, match=r"prom\.fans"):
        load_day(connect, NOV_17, PROM_TABLES, PROM_DDL, {"prom.cpu": []})

    assert connect.opened == 0


def test_a_check_hands_each_tables_day_to_the_judge_and_fails_on_its_problems(conn):
    conn.execute("CREATE TABLE fans (day date NOT NULL, rpm integer NOT NULL)")
    conn.execute("INSERT INTO temps VALUES (?, 'daniel-box', 70.0)", (NOV_17,))
    conn.execute("INSERT INTO temps VALUES (?, 'daniel-box', 72.0)", (NOV_18,))
    conn.execute("INSERT INTO fans VALUES (?, 900)", (NOV_17,))
    connect = Borrowed(conn)
    judged = []

    def problems_of(day, temps, fans):
        judged.append((day, temps, fans))
        return ["missing host"]

    with pytest.raises(ValueError, match="quality check failed:\nmissing host"):
        check_day(
            connect,
            "prom_daily_rollup",
            NOV_17,
            ["temps", "fans"],
            problems_of,
            placeholder="?",
        )

    assert judged == [
        (
            NOV_17,
            [{"day": NOV_17, "host": "daniel-box", "max_c": 70.0}],
            [{"day": NOV_17, "rpm": 900}],
        )
    ]
    assert connect.opened == 1


def test_a_check_with_no_problems_records_the_dag_and_day_as_passed(conn):
    sqlite3.register_adapter(datetime, datetime.isoformat)
    conn.execute("ATTACH DATABASE ':memory:' AS meta")
    connect = Borrowed(conn)

    check_day(
        connect,
        "prom_daily_rollup",
        NOV_17,
        ["temps"],
        lambda day, temps: [],
        placeholder="?",
    )

    assert conn.execute("SELECT dag_id, day FROM meta.check_log").fetchall() == [
        ("prom_daily_rollup", NOV_17)
    ]
    assert connect.opened == 2


def test_a_recheck_replaces_the_days_record(conn):
    sqlite3.register_adapter(datetime, datetime.isoformat)
    conn.execute("ATTACH DATABASE ':memory:' AS meta")
    conn.execute(CHECK_DDL[0].replace("timestamptz", "text"))
    first = datetime(2026, 11, 18, 1, tzinfo=timezone.utc)

    record_check(conn, "prom_daily_rollup", NOV_17, first, placeholder="?")
    record_check(
        conn, "prom_daily_rollup", NOV_17, first.replace(hour=2), placeholder="?"
    )

    assert conn.execute("SELECT dag_id, day FROM meta.check_log").fetchall() == [
        ("prom_daily_rollup", NOV_17)
    ]


def test_a_run_loads_the_utc_day_its_interval_starts_on():
    los_angeles = timezone(timedelta(hours=-8))

    assert interval_day(datetime(2026, 11, 17, 17, 0, tzinfo=los_angeles)) == NOV_18


def test_a_task_run_with_no_data_interval_is_refused():
    with pytest.raises(ValueError, match="no data interval"):
        interval_day(None)


def test_a_check_by_season_reads_the_season_and_records_the_day(conn):
    sqlite3.register_adapter(datetime, datetime.isoformat)
    conn.execute("ATTACH DATABASE ':memory:' AS meta")
    conn.execute("CREATE TABLE weeks (season integer NOT NULL, week integer NOT NULL)")
    conn.executemany("INSERT INTO weeks VALUES (?, ?)", [(2025, 18), (2026, 1)])
    judged = []

    check_day(
        Borrowed(conn),
        "nfl_player_week",
        NOV_18,
        ["weeks"],
        lambda day, weeks: judged.append((day, weeks)) or [],
        placeholder="?",
        partition=("season", 2026),
    )

    assert judged == [(NOV_18, [{"season": 2026, "week": 1}])]
    assert conn.execute("SELECT dag_id, day FROM meta.check_log").fetchall() == [
        ("nfl_player_week", NOV_18)
    ]


def test_a_check_of_whole_tables_reads_every_row_and_records_the_day(conn):
    sqlite3.register_adapter(datetime, datetime.isoformat)
    conn.execute("ATTACH DATABASE ':memory:' AS meta")
    conn.execute(
        "CREATE TABLE predictions (season integer NOT NULL, game_id text NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO predictions VALUES (?, ?)",
        [(1999, "1999_01_MIN_ATL"), (2025, "2025_01_DAL_PHI")],
    )
    judged = []

    check_day(
        Borrowed(conn),
        "nfl_win_probability",
        NOV_18,
        ["predictions"],
        lambda day, predictions: judged.append(predictions) or [],
        placeholder="?",
        whole_tables=True,
    )

    assert judged == [
        [
            {"season": 1999, "game_id": "1999_01_MIN_ATL"},
            {"season": 2025, "game_id": "2025_01_DAL_PHI"},
        ]
    ]
    assert conn.execute("SELECT dag_id, day FROM meta.check_log").fetchall() == [
        ("nfl_win_probability", NOV_18)
    ]


class Recording:
    """A cursor that records each statement and answers `current_database()` with `database`."""

    def __init__(self, database: str):
        self.database = database
        self.statements: list[str] = []

    def execute(self, sql, *params):
        self.statements.append(sql)

    def fetchone(self):
        return (self.database,)


def test_a_schema_is_granted_to_the_reader_of_the_database_it_is_created_in():
    cursor = Recording("sports")

    ensure_schema(
        cursor, "nfl", ["CREATE TABLE IF NOT EXISTS nfl.play (season integer)"]
    )

    assert [s for s in cursor.statements if s.startswith("GRANT")] == [
        "GRANT USAGE ON SCHEMA nfl TO sports_reader",
        "GRANT SELECT ON ALL TABLES IN SCHEMA nfl TO sports_reader",
    ]


def test_each_stores_init_script_creates_its_reader_as_database_reader():
    # fact: k8s/roles/sports-db/CLAUDE.md#One `sports` database, a writer and a read-only role
    databases = {}
    for script in INIT_SCRIPTS:
        text = script.read_text()
        for database in re.findall(r"CREATE DATABASE (\w+)", text):
            databases[database] = bool(
                re.search(rf"CREATE ROLE {database}_reader LOGIN", text)
            )

    assert databases == {"warehouse": True, "sports": True}


def test_a_check_on_the_sports_store_records_its_pass_in_the_warehouse(conn):
    sqlite3.register_adapter(datetime, datetime.isoformat)
    store = sqlite3.connect(":memory:")
    store.execute("CREATE TABLE plays (season integer NOT NULL, epa real)")
    store.execute("INSERT INTO plays VALUES (2026, 0.25)")
    conn.execute("ATTACH DATABASE ':memory:' AS meta")
    read, record = Borrowed(store), Borrowed(conn)

    check_day(
        read,
        "nfl_pbp",
        NOV_18,
        ["plays"],
        lambda day, plays: [],
        placeholder="?",
        partition=("season", 2026),
        record_in=record,
    )

    assert (read.opened, record.opened) == (1, 1)
    assert conn.execute("SELECT dag_id, day FROM meta.check_log").fetchall() == [
        ("nfl_pbp", NOV_18)
    ]
    store.close()
