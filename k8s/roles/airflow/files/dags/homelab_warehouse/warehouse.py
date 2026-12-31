"""Write one partition's rows into a warehouse table, replacing whatever it held, and read them back.

Every load DAG writes through `replace_partitions`, a daily rollup by way of `load_day`, so a
rerun or a backfill of any day, or of any season for a source keyed by season, is safe: the
partition's old rows and the new ones never coexist. A table rebuilt whole each run, such as the NFL win probabilities, writes
through `replace_tables` instead, which swaps every row of its tables at once. The functions
serve both stores: the `warehouse` database, and sports-db's `sports` database, which the
sports DAGs load. Its check task is `check_day`, which reads the day back through
`read_partition`, or a snapshot's tables through `read_table`. They all work on any DB-API connection and use no driver-specific cursor; the
DAGs pass the Postgres hook's connection, which is psycopg 3 or psycopg2 by what is installed.

Typical usage example:

    table = ("prom.series_daily", ["day", "metric", "key", "max"], rows)
    replace_partitions(conn, "day", day, [table])
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime, timezone

# One day's rows of each table a rollup fills, by the table's schema-qualified name.
TableRows = Mapping[str, Iterable[Sequence]]

# Each store's init script creates its read-only role as `<database>_reader` with no grants;
# `ensure_schema` grants it each schema.
READER_ROLE_SUFFIX = "_reader"
# Concurrent GRANTs on one catalog row fail ("tuple concurrently updated"), so every load's DDL
# takes this lock.
DDL_LOCK_KEY = 74_657_201

# One row per DAG and day whose check passed, which the freshness DAG reads.
CHECK_SCHEMA = "meta"
CHECK_TABLE = f"{CHECK_SCHEMA}.check_log"
CHECK_DDL = (
    f"CREATE TABLE IF NOT EXISTS {CHECK_TABLE} (dag_id text NOT NULL, day date NOT NULL, "
    "checked_at timestamptz NOT NULL, PRIMARY KEY (dag_id, day))",
)


class DayNotHeld(Exception):
    """The source does not wholly hold the day, so its run is skipped. Its text is the reason."""


def ensure_schema(cursor, schema: str, ddl: Iterable[str]) -> None:
    """Create a source's schema and tables if missing, and let the reader role read them.

    The reader role is the connected database's: `warehouse_reader` in the warehouse,
    `sports_reader` in the sports store. Holds a transaction-scoped advisory lock until the
    caller commits, so concurrent loads run their DDL one at a time.

    Args:
      cursor: A DB-API cursor on the warehouse or the sports database, inside a transaction.
      schema: The source's schema name, such as `prom`.
      ddl: The statements that create and update the schema's tables, each safe to run again.
    """
    cursor.execute(f"SELECT pg_advisory_xact_lock({DDL_LOCK_KEY})")
    cursor.execute("SELECT current_database()")
    (database,) = cursor.fetchone()
    reader = f"{database}{READER_ROLE_SUFFIX}"
    cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for statement in ddl:
        cursor.execute(statement)
    cursor.execute(f"GRANT USAGE ON SCHEMA {schema} TO {reader}")
    cursor.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {reader}")


def replace_partitions(
    conn,
    key_column: str,
    key: date | int,
    tables: Iterable[tuple[str, Sequence[str], Iterable[Sequence]]],
    placeholder: str = "%s",
) -> int:
    """Delete each table's rows whose `key_column` is `key`, then insert its new ones, in one transaction.

    A partition is a day for a daily rollup, or a season for a source that revises whole
    seasons. A reader never sees one table's new partition beside another's old one, and a failure
    in any table keeps every table's old rows. Each table's rows are written before the next
    table is taken from `tables`, so a generator can hold one table's rows at a time.

    Args:
      conn: A DB-API connection. It is committed once after the last table, and rolled back
        on any error.
      key_column: The column holding each row's partition key in every table.
      key: The partition being replaced.
      tables: Each table's name, schema-qualified where the database has schemas, its
        column names, and its partition's rows. Each row must carry `key` in its
        `key_column` position.
      placeholder: The driver's parameter marker; `%s` for psycopg2.

    Returns:
      The number of rows inserted across every table.

    Raises:
      ValueError: A row's key is not `key`, which would put it in another partition and
        survive that partition's next replace.
    """

    def keyed() -> Iterator[tuple[str, Sequence[str], list[tuple]]]:
        for table, columns, rows in tables:
            rows = [tuple(row) for row in rows]
            key_index = list(columns).index(key_column)
            for row in rows:
                if row[key_index] != key:
                    raise ValueError(
                        f"{table}: a row for {row[key_index]} in the {key} partition"
                    )
            yield table, columns, rows

    return _rewrite(
        conn, keyed(), f" WHERE {key_column} = {placeholder}", (key,), placeholder
    )


def replace_tables(
    conn,
    tables: Iterable[tuple[str, Sequence[str], Iterable[Sequence]]],
    placeholder: str = "%s",
) -> int:
    """Replace every row of several tables in one transaction.

    For a table rebuilt whole each run, such as the NFL win probabilities, whose next run
    can revise any season. A reader never sees one table's new rows beside another's
    old ones, and a failure in any table keeps every table's old rows. Each table's rows are
    written before the next table is taken from `tables`, so a generator can hold one table's
    rows at a time.

    Args:
      conn: A DB-API connection. It is committed once after the last table, and rolled back
        on any error.
      tables: Each table's name, its column names, and all its rows.
      placeholder: The driver's parameter marker; `%s` for psycopg2.

    Returns:
      The number of rows inserted across every table.
    """
    return _rewrite(
        conn,
        (
            (table, columns, [tuple(row) for row in rows])
            for table, columns, rows in tables
        ),
        "",
        (),
        placeholder,
    )


def _rewrite(
    conn,
    tables: Iterable[tuple[str, Sequence[str], list[tuple]]],
    where: str,
    params: tuple,
    placeholder: str,
) -> int:
    cursor = conn.cursor()
    inserted = 0
    try:
        for table, columns, rows in tables:
            cursor.execute(f"DELETE FROM {table}{where}", params)
            if rows:
                cursor.executemany(
                    f"INSERT INTO {table} ({', '.join(columns)}) "
                    f"VALUES ({', '.join([placeholder] * len(columns))})",
                    rows,
                )
            inserted += len(rows)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
    return inserted


def read_partition(
    conn, table: str, key_column: str, key: date | int, placeholder: str = "%s"
) -> list[dict]:
    """`table`'s rows whose `key_column` is `key`, each a dict keyed by column name.

    Args:
      conn: A DB-API connection.
      table: The table, schema-qualified where the database has schemas.
      key_column: The column holding each row's partition key, such as `day` or `season`.
      key: The partition read.
      placeholder: The driver's parameter marker; `%s` for psycopg.
    """
    return _select(
        conn, f"SELECT * FROM {table} WHERE {key_column} = {placeholder}", (key,)
    )


def read_table(conn, table: str) -> list[dict]:
    """Every row of `table`, each a dict keyed by column name."""
    return _select(conn, f"SELECT * FROM {table}", ())


def _select(conn, sql: str, params: tuple) -> list[dict]:
    cursor = conn.cursor()
    try:
        cursor.execute(sql, params)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
    finally:
        cursor.close()


def record_check(
    conn, dag_id: str, day: date, checked_at: datetime | None, placeholder: str = "%s"
) -> None:
    """Replace `dag_id`'s record for `day`: a pass at `checked_at`, or none when it is None."""
    cursor = conn.cursor()
    try:
        cursor.execute(
            f"DELETE FROM {CHECK_TABLE} WHERE dag_id = {placeholder} AND day = {placeholder}",
            (dag_id, day),
        )
        if checked_at is not None:
            cursor.execute(
                f"INSERT INTO {CHECK_TABLE} (dag_id, day, checked_at) "
                f"VALUES ({placeholder}, {placeholder}, {placeholder})",
                (dag_id, day, checked_at),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()


def interval_day(data_interval_start: datetime | None) -> date:
    """The UTC day a daily run loads: the day its data interval starts on.

    Raises:
      ValueError: Airflow passed no `data_interval_start`, as it does to a task run outside a
        DAG run.
    """
    if data_interval_start is None:
        raise ValueError("the task has no data interval; run it inside a DAG run")
    return data_interval_start.astimezone(timezone.utc).date()


def load_day(
    connect: Callable,
    day: date,
    tables: Mapping[str, Sequence[str]],
    ddl: Iterable[str],
    rows: TableRows,
    placeholder: str = "%s",
) -> int:
    """Write a load task's day: create its tables if missing, then replace `day` in all of them.

    Args:
      connect: Opens a DB-API connection to the database the DAG loads. It is called once.
      day: The loaded day, which every row carries in its `day` column.
      tables: Each table's schema-qualified name and its columns, in its rows' order. All of
        them share one schema.
      ddl: The statements that create and update `tables`, each safe to run again.
      rows: Each table's rows for `day`, keyed as `tables` is. An empty list clears the day.
      placeholder: The driver's parameter marker; `%s` for psycopg.

    Returns:
      The number of rows inserted across every table.

    Raises:
      KeyError: `rows` leaves out one of `tables`. Nothing is written.
      ValueError: A row's day is not `day`. Nothing is written.
    """
    partitions = [(name, columns, rows[name]) for name, columns in tables.items()]
    schema = next(iter(tables)).split(".")[0]
    conn = connect()
    try:
        cursor = conn.cursor()
        try:
            ensure_schema(cursor, schema, ddl)
        finally:
            cursor.close()
        conn.commit()
        return replace_partitions(conn, "day", day, partitions, placeholder)
    finally:
        conn.close()


def check_day(
    connect: Callable,
    dag_id: str,
    day: date,
    tables: Sequence[str],
    problems_of: Callable[..., Sequence[str]],
    placeholder: str = "%s",
    partitions: tuple[str, Sequence[int]] | None = None,
    record_in: Callable | None = None,
    whole_tables: bool = False,
) -> None:
    """Run a check task: read the day back, fail on any problem, or record that it passed.

    The record is what `warehouse_freshness` reads, so a check that passes without calling
    this reads as a missing day. A failed check removes the day's earlier pass, and a later
    check that passes the same day records it again.

    Args:
      connect: Opens a DB-API connection to the database the DAG loads, such as a Postgres
        hook's `get_conn`. It is called once to read.
      dag_id: The checked DAG.
      day: The checked day.
      tables: The tables the DAG loads, each with its day in a `day` column unless
        `partitions` names another key.
      problems_of: Called with `day` and then each table's rows for one partition, as
        `read_partition` returns them, in `tables` order. Returns the check's findings; empty
        when the partition is trustworthy.
      placeholder: The driver's parameter marker; `%s` for psycopg.
      partitions: The column and keys each table is read back by, for a table partitioned by
        something other than its day, such as `("season", [2025, 2026])`. One key's rows are
        read and judged at a time, up to the first key that fails, and the day passes only
        when every key does. The record still names `day`, the day the load ran for.
      record_in: Opens a connection to the warehouse, for a DAG that loads the sports store;
        `connect` when None. The record goes there because `warehouse_freshness` reads the
        warehouse's `meta.check_log` alone.
      whole_tables: Read every row of each table, for a source `replace_tables` loads; the
        record still names `day`. `partitions` is then unused.

    Raises:
      ValueError: `problems_of` found a problem.
    """
    key_column, keys = partitions or ("day", [day])
    problems: Sequence[str] = []
    conn = connect()
    try:
        for key in keys:
            # The rows go straight to the judge, so one partition is in memory at a time.
            problems = problems_of(
                day,
                *[
                    read_table(conn, table)
                    if whole_tables
                    else read_partition(conn, table, key_column, key, placeholder)
                    for table in tables
                ],
            )
            if problems:
                break
    finally:
        conn.close()
    # DECIDED: a sports DAG records its pass in the warehouse, so the one ledger survives a lost
    # store and a store outage names each sports DAG in the freshness /fail ping (2026-12-18).
    conn = (record_in or connect)()
    try:
        cursor = conn.cursor()
        try:
            ensure_schema(cursor, CHECK_SCHEMA, CHECK_DDL)
        finally:
            cursor.close()
        conn.commit()
        passed_at = None if problems else datetime.now(timezone.utc)
        record_check(conn, dag_id, day, passed_at, placeholder)
    finally:
        conn.close()
    if problems:
        raise ValueError("quality check failed:\n" + "\n".join(problems))
