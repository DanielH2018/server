"""The season a nflverse load reads, the download and the CSV reader and field parsers.

nflverse publishes one file per season, 1999 onward, as release assets of
`nflverse/nflverse-data`. A release asset is read by its direct URL with no token, so it spends
none of the GitHub API quota `github_daily_rollup` shares. `nfl_plays` holds the tables.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    for season in seasons_to_load(requested, loaded_seasons(conn, "nfl.play"), today):
        records = csv_records(download(url_of(season)))
"""

import csv
import gzip
import io
import urllib.request
from collections.abc import Callable, Collection, Iterator, Sequence
from datetime import date, timedelta

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
FIRST_SEASON = 1999
# Days from the season's Thursday kickoff to the Monday when week 1's Sunday games are published.
ROLLOVER_DAYS = 4
SCHEMA = "nfl"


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
