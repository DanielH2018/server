"""Parse nflverse play-by-play, schedules and season rosters for the sports store, one season at a time.

nflverse-data publishes play-by-play as `play_by_play_<season>.csv.gz` in its `pbp` release and
season rosters as `roster_<season>.csv.gz` in its `rosters` release, 1999 onward, and every
season's schedule in one `games.csv.gz` in its `schedules` release. Each is read by its direct
release-asset URL with no token. Every play joins its game and its players' rosters, so a
season's three tables load together, the play-by-play last: a season counts as loaded once
`nfl.play` holds it.

Each table keeps a typed subset of its file's columns, and the rest are dropped. A play-by-play
row has 372 columns; `PLAY` keeps the game state, the play's outcome, its main players and the
nflverse model values (EP, EPA, WP, CPOE). Adding a column is an `ALTER TABLE` and a reload of
every season, which the store re-derives from nflverse at no cost.

Play-by-play is CC BY 4.0, so a board or notebook that shows it credits nflverse.
Data: nflverse (https://github.com/nflverse/nflverse-data).

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    games = nfl.download(GAMES_URL)
    for season in seasons:
        tables = season_tables(season, games)
        rows = ((t.name, t.column_names, rows) for t, rows in tables)
        replace_partitions(conn, "season", season, rows)
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import date

from . import nfl_stats as nfl
from .sports_tables import DATE, INTEGER, REAL, TEXT, Table, typed

GAMES_URL = f"{nfl.RELEASES}/schedules/games.csv.gz"
GAME_TYPES = ("REG", "WC", "DIV", "CON", "SB")
# Outside every play's EPA from 1999 to 2026, which runs from about -13 to 10.
EPA_BOUNDS = (-20.0, 20.0)

GAME = Table(
    "nfl.game",
    (("game_id", TEXT), ("season", INTEGER), ("game_type", TEXT), ("week", INTEGER))
    + (("gameday", DATE),)
    + typed(TEXT, "weekday", "gametime", "away_team", "home_team", "location")
    + typed(INTEGER, "away_score", "home_score", "result", "total", "overtime")
    + typed(INTEGER, "away_rest", "home_rest", "div_game", "temp", "wind")
    + typed(REAL, "spread_line", "total_line")
    + typed(TEXT, "roof", "surface", "away_qb_id", "home_qb_id", "away_qb_name")
    + typed(TEXT, "home_qb_name", "away_coach", "home_coach", "referee")
    + typed(TEXT, "stadium_id", "stadium"),
    key=("game_id",),
)

# A season roster names some players twice and some with no `gsis_id`, so it has no key.
# The 1999 file has no `week`, `game_type` or `draft_number`.
ROSTER = Table(
    "nfl.roster",
    (("season", INTEGER), ("team", TEXT), ("gsis_id", TEXT))
    + typed(TEXT, "full_name", "first_name", "last_name", "position")
    + typed(TEXT, "depth_chart_position", "status", "college")
    + (("jersey_number", INTEGER), ("birth_date", DATE))
    + typed(INTEGER, "height", "weight", "years_exp", "entry_year", "rookie_year")
    + (("draft_club", TEXT), ("draft_number", INTEGER), ("week", INTEGER))
    + typed(TEXT, "game_type", "pfr_id", "espn_id", "sleeper_id"),
    optional=frozenset({"week", "game_type", "draft_number"}),
)

PLAY = Table(
    "nfl.play",
    (("season", INTEGER), ("week", INTEGER), ("season_type", TEXT))
    + (("game_id", TEXT), ("play_id", INTEGER), ("game_date", DATE))
    + typed(TEXT, "home_team", "away_team", "posteam", "defteam", "posteam_type")
    + typed(INTEGER, "qtr", "down", "ydstogo", "yardline_100", "goal_to_go")
    + typed(INTEGER, "game_seconds_remaining", "drive", "posteam_score")
    + typed(INTEGER, "defteam_score", "score_differential")
    + typed(TEXT, "play_type", "description")
    + typed(INTEGER, "yards_gained", "shotgun", "no_huddle", "qb_dropback")
    + typed(INTEGER, "qb_scramble", "air_yards", "yards_after_catch")
    + typed(TEXT, "pass_length", "pass_location", "run_location", "run_gap")
    + typed(INTEGER, "pass", "rush", "special", "first_down", "touchdown")
    + typed(INTEGER, "interception", "sack", "fumble_lost", "complete_pass")
    + typed(INTEGER, "success", "penalty", "penalty_yards", "kick_distance")
    + typed(TEXT, "penalty_team", "penalty_type", "field_goal_result")
    + typed(TEXT, "passer_player_id", "passer_player_name", "receiver_player_id")
    + typed(TEXT, "receiver_player_name", "rusher_player_id", "rusher_player_name")
    + typed(REAL, "ep", "epa", "wp", "wpa", "vegas_wp", "air_epa", "yac_epa")
    + typed(REAL, "qb_epa", "cp", "cpoe", "xpass", "pass_oe"),
    key=("game_id", "play_id"),
    sources={"description": "desc"},
)

TABLES = (GAME, ROSTER, PLAY)
DDL = tuple(statement for table in TABLES for statement in table.ddl)


def play_url(season: int) -> str:
    """The release-asset URL of one season's play-by-play."""
    return f"{nfl.RELEASES}/pbp/play_by_play_{season}.csv.gz"


def roster_url(season: int) -> str:
    """The release-asset URL of one season's rosters."""
    return f"{nfl.RELEASES}/rosters/roster_{season}.csv.gz"


def game_rows(season: int, gzipped_games: bytes) -> list[tuple]:
    """The `nfl.game` rows of one season, from the schedule file that holds every season."""
    records = nfl.csv_records(gzipped_games)
    return GAME.rows(record for record in records if int(record["season"]) == season)


def roster_rows(gzipped_roster: bytes) -> list[tuple]:
    """Every `nfl.roster` row in one season's roster file."""
    return ROSTER.rows(nfl.csv_records(gzipped_roster))


def play_rows(gzipped_plays: bytes) -> list[tuple]:
    """Every `nfl.play` row in one season's play-by-play file."""
    return PLAY.rows(nfl.csv_records(gzipped_plays))


def season_tables(
    season: int, gzipped_games: bytes, download: Callable[[str], bytes] = nfl.download
) -> Iterator[tuple[Table, list[tuple]]]:
    """Each table with its rows for one season, in `TABLES` order, so the play-by-play loads last.

    Each table's file is downloaded and parsed only when the caller asks for it, so a caller
    that writes each table before the next holds one table's rows at a time.

    Args:
      season: The season loaded.
      gzipped_games: The schedule file of every season, downloaded once per run.
      download: Reads a release asset's bytes by its URL.
    """
    yield GAME, game_rows(season, gzipped_games)
    yield ROSTER, roster_rows(download(roster_url(season)))
    yield PLAY, play_rows(download(play_url(season)))


def _week_problems(where: str, row: Mapping) -> list[str]:
    if row["week"] is None or not 1 <= row["week"] <= nfl.LAST_WEEK:
        return [f"{where}: week {row['week']} outside 1-{nfl.LAST_WEEK}"]
    return []


def quality_problems(
    day: date,
    games: Sequence[Mapping],
    rosters: Sequence[Mapping],
    plays: Sequence[Mapping],
) -> list[str]:
    """Every reason one season's loaded tables are not trustworthy; empty when they are.

    `day` is the day the load ran for, which names the check's record. Every season nflverse
    holds has a schedule, rosters and at least one week of plays, so an empty table means the
    read failed.
    """
    problems = [
        f"{day}: {table.name} loaded no rows for the season"
        for table, rows in zip(TABLES, (games, rosters, plays), strict=True)
        if not rows
    ]
    for game in games:
        where = f"{day}: game {game['game_id']}"
        problems += _week_problems(where, game)
        if game["game_type"] not in GAME_TYPES:
            problems.append(f"{where}: game type {game['game_type']}")
    for play in plays:
        where = f"{day}: play {play['game_id']} {play['play_id']}"
        problems += _week_problems(where, play)
        if play["season_type"] not in nfl.SEASON_TYPES:
            problems.append(f"{where}: season type {play['season_type']}")
        epa = play["epa"]
        if epa is not None and not EPA_BOUNDS[0] <= epa <= EPA_BOUNDS[1]:
            problems.append(f"{where}: EPA {epa}")
    return problems
