"""Load nflverse's weekly NFL player stats into `nfl.player_week`, one season at a time.

nflverse publishes one `stats_player_week_<season>.csv.gz` per season, 1999 onward, as assets
of the `stats_player` release of `nflverse/nflverse-data`, and rebuilds whole seasons when it
corrects a stat. So a load replaces one season in one transaction, and the nightly run reloads
the current season and backfills every season the store lacks. The file is read by its
direct release-asset URL with no token, so it spends none of the GitHub API quota
`github_daily_rollup` shares.

The table keeps the columns the fantasy and box-score questions read; every other column in
the file is dropped. Data: nflverse (https://github.com/nflverse/nflverse-data).

The season plan, the download and the CSV reader serve every nflverse DAG; `nfl_pbp` holds the
play-by-play, schedule and roster parses.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    for season in seasons_to_load(requested, loaded_seasons(conn, TABLE), today):
        rows = player_rows(season, download(season_url(season)))
"""

import csv
import gzip
import io
import urllib.request
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import date, timedelta

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
RELEASE_URL = f"{RELEASES}/stats_player"
FIRST_SEASON = 1999
# Days from the season's Thursday kickoff to the Monday when week 1's Sunday games are published.
ROLLOVER_DAYS = 4
SEASON_TYPES = ("REG", "POST")
# The regular season's 18 weeks plus four playoff rounds, numbered on from it.
LAST_WEEK = 22
# Outside the weekly PPR scores the file has held since 1999, which run from -4 to about 50.
PPR_BOUNDS = (-20.0, 80.0)

SCHEMA = "nfl"
TABLE = f"{SCHEMA}.player_week"
TEXT_COLUMNS = (
    "player_id",
    "player_name",
    "position",
    "team",
    "opponent_team",
    "game_id",
)
COUNT_COLUMNS = (
    "completions",
    "attempts",
    "passing_yards",
    "passing_tds",
    "passing_interceptions",
    "carries",
    "rushing_yards",
    "rushing_tds",
    "receptions",
    "targets",
    "receiving_yards",
    "receiving_tds",
)
POINT_COLUMNS = ("fantasy_points", "fantasy_points_ppr")
COLUMNS = (
    ("season", "week", "season_type") + TEXT_COLUMNS + COUNT_COLUMNS + POINT_COLUMNS
)
DDL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} (season integer NOT NULL, week integer NOT NULL, "
    "season_type text NOT NULL, player_id text NOT NULL, "
    + "".join(f"{column} text, " for column in TEXT_COLUMNS[1:])
    + "".join(f"{column} integer, " for column in COUNT_COLUMNS)
    + "".join(f"{column} double precision, " for column in POINT_COLUMNS)
    + "PRIMARY KEY (season, season_type, week, player_id))",
)


def kickoff(year: int) -> date:
    """The day `year`'s NFL season opens: the Thursday after Labor Day, September's first Monday."""
    first = date(year, 9, 1)
    labor_day = first + timedelta(days=(0 - first.weekday()) % 7)
    return labor_day + timedelta(days=3)


def current_season(today: date) -> int:
    """The season a nightly run loads on `today`.

    A season runs from its September kickoff into February of the next year, and the
    offseason reloads the season just finished, so every day names a season whose file
    exists. The new season starts `ROLLOVER_DAYS` after kickoff, once its first Sunday is
    published.
    """
    if today >= kickoff(today.year) + timedelta(days=ROLLOVER_DAYS):
        return today.year
    return today.year - 1


def seasons_to_load(
    requested: Sequence[int], loaded: Collection[int], today: date
) -> list[int]:
    """The seasons a run loads: each one `requested`, or else the current season and a backfill.

    A scheduled run passes no seasons. It reloads the current season, then every past season
    from `FIRST_SEASON` that `loaded` lacks, newest first, so one run fills an empty store and
    a full store reloads only the current season.

    Raises:
      ValueError: A requested season is before `FIRST_SEASON` or after the current one.
    """
    current = current_season(today)
    outside = [s for s in requested if not FIRST_SEASON <= s <= current]
    if outside:
        raise ValueError(
            f"seasons {outside} are outside {FIRST_SEASON}-{current}, the seasons nflverse holds"
        )
    if requested:
        return sorted(set(requested))
    missing = [s for s in reversed(missing_seasons(loaded, today)) if s != current]
    return [current, *missing]


def missing_seasons(loaded: Collection[int], today: date) -> list[int]:
    """Every season from `FIRST_SEASON` to the current one that `loaded` lacks, oldest first.

    An empty list means the store holds every season nflverse publishes.
    """
    return sorted(set(range(FIRST_SEASON, current_season(today) + 1)) - set(loaded))


def loaded_seasons(conn, table: str) -> set[int]:
    """The seasons `table` holds at least one row of."""
    cursor = conn.cursor()
    try:
        cursor.execute(f"SELECT DISTINCT season FROM {table}")
        return {season for (season,) in cursor.fetchall()}
    finally:
        cursor.close()


def season_url(season: int) -> str:
    """The release-asset URL of one season's weekly player stats."""
    return f"{RELEASE_URL}/stats_player_week_{season}.csv.gz"


def download(url: str, opener: Callable = urllib.request.urlopen) -> bytes:
    """One nflverse release asset's bytes, as nflverse publishes them."""
    with opener(url, timeout=120) as response:
        return response.read()


def csv_records(gzipped_csv: bytes) -> Iterator[dict[str, str]]:
    """Each record of a gzipped CSV, decompressed as it is read.

    A play-by-play season is about 100 MB of text, so the text is never held whole.
    """
    with gzip.GzipFile(fileobj=io.BytesIO(gzipped_csv)) as raw:
        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))


def as_text(value: str) -> str | None:
    """A CSV field as text, or NULL for an empty one."""
    return value or None


def as_integer(value: str) -> int | None:
    """A CSV field as an integer, or NULL for an empty one."""
    return int(value) if value else None


def as_real(value: str) -> float | None:
    """A CSV field as a float, or NULL for an empty one."""
    return float(value) if value else None


def _row(season: int, record: Mapping[str, str]) -> tuple:
    if int(record["season"]) != season:
        raise ValueError(
            f"{record['player_id']}: a {record['season']} row in the {season} file"
        )
    return (
        (season, int(record["week"]), record["season_type"], record["player_id"])
        + (as_text(record["player_display_name"]) or as_text(record["player_name"]),)
        + tuple(as_text(record[column]) for column in TEXT_COLUMNS[2:])
        + tuple(as_integer(record[column]) for column in COUNT_COLUMNS)
        + tuple(as_real(record[column]) for column in POINT_COLUMNS)
    )


def player_rows(season: int, gzipped_csv: bytes) -> list[tuple]:
    """Every `player_week` row in one season's file, in `COLUMNS` order.

    A player's display name is the name, or the abbreviated one where the file has no display
    name. An empty field is NULL.

    Raises:
      ValueError: A row names another season.
      KeyError: The file lacks a column the table keeps.
    """
    return [_row(season, record) for record in csv_records(gzipped_csv)]


def quality_problems(day: date, rows: Sequence[Mapping]) -> list[str]:
    """Every reason one season's loaded rows are not trustworthy; empty when they are.

    `day` is the day the load ran for, which names the check's record. Every season nflverse
    holds has at least one week of games, so a season with no rows means the read failed.
    """
    if not rows:
        return [f"{day}: the season loaded no rows"]
    problems = []
    for row in rows:
        where = f"{day}: {row['season']} week {row['week']} {row['player_id']}"
        if not 1 <= row["week"] <= LAST_WEEK:
            problems.append(f"{where}: week outside 1-{LAST_WEEK}")
        if row["season_type"] not in SEASON_TYPES:
            problems.append(f"{where}: season type {row['season_type']}")
        ppr = row["fantasy_points_ppr"]
        if ppr is not None and not PPR_BOUNDS[0] <= ppr <= PPR_BOUNDS[1]:
            problems.append(f"{where}: {ppr} PPR points")
    return problems
