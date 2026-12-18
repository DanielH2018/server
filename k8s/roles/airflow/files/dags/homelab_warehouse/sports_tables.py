"""The typed table a sports source's file loads into: its columns, its key and how each field parses.

Every sports loader declares its tables as `Table`s, so one class owns the DDL and the CSV-to-row
parse: nflverse's play-by-play, schedules and rosters, and the Lahman database and the Chadwick
register.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    PEOPLE = Table("lahman.people", typed(TEXT, "player_id", "name_last"), key=("player_id",))
    ensure_schema(cursor, "lahman", PEOPLE.ddl)
    rows = PEOPLE.rows(records)
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from .nfl_stats import as_integer, as_real, as_text

TEXT = "text"
INTEGER = "integer"
REAL = "double precision"
DATE = "date"
PARSERS = {
    TEXT: as_text,
    INTEGER: as_integer,
    REAL: as_real,
    DATE: lambda value: date.fromisoformat(value) if value else None,
}


@dataclass(frozen=True)
class Table:
    """One sports table: its typed columns, its primary key, and the file fields they come from.

    `sources` names a column's field in the file when the two differ, such as play-by-play's
    `desc`, which Postgres reserves. `optional` holds the columns an older season's file lacks,
    which are NULL there.
    """

    name: str
    columns: tuple[tuple[str, str], ...]
    key: tuple[str, ...] = ()
    sources: Mapping[str, str] = field(default_factory=dict)
    optional: frozenset[str] = frozenset()

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column for column, _ in self.columns)

    @property
    def ddl(self) -> tuple[str, ...]:
        """The table's `CREATE TABLE IF NOT EXISTS`, then its index on `season` when it has one.

        Every season-keyed load deletes one season and most reads pick one, so such a table
        indexes it.
        """
        columns = [
            f"{column} {kind}"
            + (" NOT NULL" if column in self.key + ("season",) else "")
            for column, kind in self.columns
        ]
        if self.key:
            columns.append(f"PRIMARY KEY ({', '.join(self.key)})")
        create = f"CREATE TABLE IF NOT EXISTS {self.name} ({', '.join(columns)})"
        if "season" not in self.column_names:
            return (create,)
        index = f"{self.name.split('.')[-1]}_season"
        return (create, f"CREATE INDEX IF NOT EXISTS {index} ON {self.name} (season)")

    def rows(self, records: Iterable[Mapping[str, str]]) -> list[tuple]:
        """Each record as a row in `column_names` order; an empty field is NULL.

        Raises:
          KeyError: A record lacks a field the table keeps and does not hold `optional`.
          ValueError: A field does not parse as its column's type.
        """
        fields = [
            (self.sources.get(column, column), PARSERS[kind], column in self.optional)
            for column, kind in self.columns
        ]
        return [
            tuple(
                parse(record.get(source, "") if optional else record[source])
                for source, parse, optional in fields
            )
            for record in records
        ]


def typed(kind: str, *names: str) -> tuple[tuple[str, str], ...]:
    """Each of `names` as a column of `kind`."""
    return tuple((name, kind) for name in names)
