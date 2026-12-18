"""Parse the Lahman baseball database and the Chadwick register for the sports store.

SABR publishes the Lahman database's CSV version as a Box shared folder, one file per table,
replaced whole each winter with the season just played. Box serves a file by an ID that changes
whenever SABR uploads it again, so `lahman_tables` reads each file's ID by its name from the
share's pages before it downloads. The share lists 20 files per page. The database is
CC BY-SA 3.0 by its readme, so a board or notebook that shows it credits SABR.

The Chadwick Bureau publishes its register of people in baseball as 16 CSVs on GitHub, read
with no token from raw.githubusercontent.com. It links each person's IDs at MLBAM, Retrosheet,
Baseball-Reference and FanGraphs; a Lahman `playerID` reaches it through the Lahman person's
`bbrefID` or `retroID`. The register is ODC-By, so a board that shows it credits the Chadwick
Baseball Bureau. `register_rows` keeps the people who hold one of those four IDs and drops the
rest, mostly minor leaguers.

Both sources are whole snapshots, so a load replaces every row of their tables. A field the
2025 release's schema names and a later release drops fails the load with a `KeyError` that
names it.

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    tables = lahman_tables(nfl.download)
    replace_tables(conn, ((t.name, t.column_names, rows) for t, rows in tables))
"""

import csv
import io
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import date

from .sports_tables import DATE, INTEGER, REAL, TEXT, Table

BOX = "https://sabr.app.box.com"
LAHMAN_SHARE = "y1prhc795jk8zvmelfd3jq7tl389y6cd"
REGISTER_DATA = "https://raw.githubusercontent.com/chadwickbureau/register/master/data"
REGISTER_URLS = tuple(f"{REGISTER_DATA}/people-{digit:x}.csv" for digit in range(16))
FIRST_SEASON = 1871
# The newest season may lag the day by up to two years: SABR publishes each winter.
NEWEST_SEASON_LAG = 2
# About 97% of the 2025 release's people resolve; a fall below this means a join key moved.
CROSSWALK_FLOOR = 0.9

_SHARED_FILE = re.compile(r'"typedID":"(f_\d+)","type":"file"[^{}]*?"name":"([^"]+)"')
_PAGE_COUNT = re.compile(r'"pageCount":(\d+)')


def _lahman(name: str, key: tuple[str, ...], *fields: tuple[str, str]) -> Table:
    """A Lahman table whose columns are each `(kind, fields)` group's fields, snake-cased.

    `fields` is space-separated Lahman field names. A field's column is its lowercase name,
    or the name before `=` where one is given, as `doubles=2B`.
    """
    columns, sources = [], {}
    for kind, names in fields:
        for spec in names.split():
            column, _, source = (
                spec.partition("=") if "=" in spec else (spec.lower(), "", spec)
            )
            columns.append((column, kind))
            if column != source:
                sources[column] = source
    return Table(name, tuple(columns), key=key, sources=sources)


PEOPLE = _lahman(
    "lahman.people",
    ("player_id",),
    (TEXT, "player_id=playerID"),
    (INTEGER, "birth_year=birthYear birth_month=birthMonth birth_day=birthDay"),
    (TEXT, "birth_country=birthCountry birth_state=birthState birth_city=birthCity"),
    (INTEGER, "death_year=deathYear death_month=deathMonth death_day=deathDay"),
    (TEXT, "name_first=nameFirst name_last=nameLast name_given=nameGiven"),
    (INTEGER, "weight height"),
    (TEXT, "bats throws"),
    (DATE, "debut final_game=finalGame"),
    (TEXT, "bbref_id=bbrefID retro_id=retroID"),
)
TEAMS = _lahman(
    "lahman.teams",
    ("season", "team_id"),
    (INTEGER, "season=yearID"),
    (TEXT, "league_id=lgID team_id=teamID franch_id=franchID div_id=divID"),
    (INTEGER, "rank=Rank G g_home=Ghome W L"),
    (TEXT, "div_win=DivWin wc_win=WCWin lg_win=LgWin ws_win=WSWin"),
    (INTEGER, "R AB H doubles=2B triples=3B HR BB SO SB CS HBP SF RA ER"),
    (REAL, "ERA"),
    (INTEGER, "CG SHO SV ip_outs=IPouts HA HRA BBA SOA E DP"),
    (REAL, "FP"),
    (TEXT, "name park"),
    (INTEGER, "attendance BPF PPF"),
    (TEXT, "team_id_br=teamIDBR team_id_retro=teamIDretro"),
)
BATTING = _lahman(
    "lahman.batting",
    ("player_id", "season", "stint"),
    (TEXT, "player_id=playerID"),
    (INTEGER, "season=yearID stint"),
    (TEXT, "team_id=teamID league_id=lgID"),
    (INTEGER, "G AB R H doubles=2B triples=3B HR RBI SB CS BB SO IBB HBP SH SF GIDP"),
)
PITCHING = _lahman(
    "lahman.pitching",
    ("player_id", "season", "stint"),
    (TEXT, "player_id=playerID"),
    (INTEGER, "season=yearID stint"),
    (TEXT, "team_id=teamID league_id=lgID"),
    (INTEGER, "W L G GS CG SHO SV ip_outs=IPouts H ER HR BB SO"),
    (REAL, "ba_opp=BAOpp ERA"),
    (INTEGER, "IBB WP HBP BK BFP GF R SH SF GIDP"),
)
# Each Lahman table with the file the share holds it in, in load order.
LAHMAN = (
    (PEOPLE, "People.csv"),
    (TEAMS, "Teams.csv"),
    (BATTING, "Batting.csv"),
    (PITCHING, "Pitching.csv"),
)
LAHMAN_DDL = tuple(statement for table, _ in LAHMAN for statement in table.ddl)

REGISTER = Table(
    "chadwick.people",
    (("key_person", TEXT), ("key_uuid", TEXT), ("key_mlbam", INTEGER))
    + (("key_retro", TEXT), ("key_bbref", TEXT), ("key_bbref_minors", TEXT))
    + (("key_fangraphs", INTEGER),)
    + tuple(
        (column, TEXT)
        for column in ("name_last", "name_first", "name_given", "name_suffix")
    )
    + tuple(
        (column, INTEGER)
        for column in (
            "birth_year",
            "birth_month",
            "birth_day",
            "death_year",
            "death_month",
            "death_day",
            "pro_played_first",
            "pro_played_last",
            "mlb_played_first",
            "mlb_played_last",
        )
    ),
    key=("key_person",),
)
# A register row is kept when it holds one of these IDs.
REGISTER_KEYS = ("key_mlbam", "key_retro", "key_bbref", "key_fangraphs")


def share_page_url(page: int) -> str:
    """The URL of one page of the Lahman share's file list."""
    return f"{BOX}/s/{LAHMAN_SHARE}?page={page}"


def lahman_file_url(file_id: str) -> str:
    """The URL Box serves one file of the Lahman share at, by its ID such as `f_2084263017537`."""
    return (
        f"{BOX}/index.php?rm=box_download_shared_file"
        f"&shared_name={LAHMAN_SHARE}&file_id={file_id}"
    )


def shared_files(page_html: str) -> tuple[dict[str, str], int]:
    """Each file's ID by its name on one page of a Box share, and the share's page count.

    Raises:
      ValueError: The page names no page count, so it is not a Box folder share's page.
    """
    pages = _PAGE_COUNT.search(page_html)
    if pages is None:
        raise ValueError("the Box page names no page count")
    files = {name: file_id for file_id, name in _SHARED_FILE.findall(page_html)}
    return files, int(pages.group(1))


def lahman_file_ids(download: Callable[[str], bytes]) -> dict[str, str]:
    """Each file's ID by its name across every page of the Lahman share.

    Args:
      download: Reads a URL's bytes.
    """
    files, pages = shared_files(download(share_page_url(1)).decode())
    for page in range(2, pages + 1):
        files |= shared_files(download(share_page_url(page)).decode())[0]
    return files


def records(data: bytes) -> Iterator[dict[str, str]]:
    """Each record of a CSV file; a leading byte-order mark is dropped.

    SABR's `People.csv` and `Teams.csv` open with one, and `Batting.csv` does not.
    """
    yield from csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))


def lahman_tables(
    download: Callable[[str], bytes],
) -> Iterator[tuple[Table, list[tuple]]]:
    """Each Lahman table with all its rows, in `LAHMAN` order.

    Each file is downloaded and parsed only when the caller asks for it, so a caller that
    writes each table before the next holds one table's rows at a time.

    Args:
      download: Reads a URL's bytes.

    Raises:
      ValueError: The share lists no file a table loads from, as a restructured release
        would.
    """
    files = lahman_file_ids(download)
    for table, name in LAHMAN:
        if name not in files:
            raise ValueError(
                f"the Lahman share lists no {name}; it lists {', '.join(sorted(files))}"
            )
        yield table, table.rows(records(download(lahman_file_url(files[name]))))


def register_rows(files: Iterable[bytes]) -> list[tuple]:
    """The `chadwick.people` rows of every register file that hold an ID in `REGISTER_KEYS`."""
    return REGISTER.rows(
        record
        for data in files
        for record in records(data)
        if any(record[key] for key in REGISTER_KEYS)
    )


def crosswalk_share(people: Sequence[Mapping], register: Sequence[Mapping]) -> float:
    """The share of Lahman people whose `bbref_id` or `retro_id` names a register row."""
    bbref = {row["key_bbref"] for row in register if row["key_bbref"]}
    retro = {row["key_retro"] for row in register if row["key_retro"]}
    linked = sum(
        1
        for person in people
        if person["bbref_id"] in bbref or person["retro_id"] in retro
    )
    return linked / len(people) if people else 0.0


def quality_problems(
    day: date,
    teams: Sequence[Mapping],
    people: Sequence[Mapping],
    register: Sequence[Mapping],
) -> list[str]:
    """Every reason the loaded snapshot is not trustworthy; empty when it is.

    `day` is the day the load ran, which names the check's record. Every season from
    `FIRST_SEASON` to the newest must hold teams, the newest must be at most
    `NEWEST_SEASON_LAG` years before `day`, and at least `CROSSWALK_FLOOR` of the Lahman
    people must reach the register.
    """
    problems = [
        f"{day}: {name} holds no rows"
        for name, rows in (
            (TEAMS.name, teams),
            (PEOPLE.name, people),
            (REGISTER.name, register),
        )
        if not rows
    ]
    if teams:
        seasons = {team["season"] for team in teams}
        newest = max(seasons)
        missing = sorted(set(range(FIRST_SEASON, newest + 1)) - seasons)
        if missing:
            problems.append(f"{day}: {TEAMS.name} holds no teams for {missing}")
        if newest < day.year - NEWEST_SEASON_LAG:
            problems.append(f"{day}: the newest Lahman season is {newest}")
    if people and register:
        share = crosswalk_share(people, register)
        if share < CROSSWALK_FLOOR:
            problems.append(
                f"{day}: {share:.0%} of Lahman people reach the register, "
                f"below {CROSSWALK_FLOOR:.0%}"
            )
    return problems
