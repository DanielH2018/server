"""Parse nflverse's play-by-play, schedules, rosters and weekly player stats for the sports store.

nflverse-data publishes play-by-play as `play_by_play_<season>.csv.gz` in its `pbp` release,
season rosters as `roster_<season>.csv.gz` in its `rosters` release and player stats as
`stats_player_week_<season>.csv.gz` in its `stats_player` release, 1999 onward, and every
season's schedule in one `games.csv.gz` in its `schedules` release. Each is read by its direct
release-asset URL with no token. nflverse rebuilds whole seasons when it corrects a stat, so
a season's three files replace its rows together, the play-by-play last: a season counts as
loaded once `nfl.play` holds it. The schedule table is replaced whole each run, so next
season's games are there as soon as nflverse publishes them.

Each table keeps a typed subset of its file's columns, and the rest are dropped. A play-by-play
row has 372 columns; `PLAY` keeps the game state, the play's outcome, its main players and the
nflverse model values (EP, EPA, WP, CPOE). Adding a column is an `ALTER TABLE` and a reload of
every season, which the store re-derives from nflverse at no cost.

Play-by-play is CC BY 4.0, so a board or notebook that shows it credits nflverse.
Data: nflverse (https://github.com/nflverse/nflverse-data).

Stdlib only, so the repo's tests import it without Airflow.

Typical usage example:

    games = game_rows(nfl.download(GAMES_URL), today)
    replace_tables(conn, [(GAME.name, GAME.column_names, games)])
    for season in seasons:
        tables = season_tables(season)
        rows = ((t.name, t.column_names, rows) for t, rows in tables)
        replace_partitions(conn, "season", season, rows)
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import date

from . import nfl_stats as nfl
from .sports_tables import DATE, INTEGER, REAL, TEXT, Table, typed

GAMES_URL = f"{nfl.RELEASES}/schedules/games.csv.gz"
GAME_TYPES = ("REG", "WC", "DIV", "CON", "SB")
SEASON_TYPES = ("REG", "POST")
# The regular season's 18 weeks plus four playoff rounds, numbered on from it.
LAST_WEEK = 22
# Outside every play's EPA from 1999 to 2026, which runs from about -13 to 10.
EPA_BOUNDS = (-20.0, 20.0)
# Outside the weekly PPR scores the file has held since 1999, which run from -4 to about 50.
PPR_BOUNDS = (-20.0, 80.0)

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

PLAYER_WEEK = Table(
    "nfl.player_week",
    (("season", INTEGER), ("week", INTEGER), ("season_type", TEXT))
    + typed(TEXT, "player_id", "player_name", "position", "team", "opponent_team")
    + (("game_id", TEXT),)
    + typed(INTEGER, "completions", "attempts", "passing_yards", "passing_tds")
    + typed(INTEGER, "passing_interceptions", "carries", "rushing_yards", "rushing_tds")
    + typed(INTEGER, "receptions", "targets", "receiving_yards", "receiving_tds")
    + typed(REAL, "fantasy_points", "fantasy_points_ppr"),
    key=("season", "season_type", "week", "player_id"),
    # The display name is the name, or the abbreviated one where the file has no display name.
    sources={"player_name": "player_display_name"},
    fallbacks={"player_name": "player_name"},
)

TABLES = (GAME, ROSTER, PLAYER_WEEK, PLAY)
DDL = tuple(statement for table in TABLES for statement in table.ddl)


def play_url(season: int) -> str:
    """The release-asset URL of one season's play-by-play."""
    return f"{nfl.RELEASES}/pbp/play_by_play_{season}.csv.gz"


def roster_url(season: int) -> str:
    """The release-asset URL of one season's rosters."""
    return f"{nfl.RELEASES}/rosters/roster_{season}.csv.gz"


def player_week_url(season: int) -> str:
    """The release-asset URL of one season's weekly player stats."""
    return f"{nfl.RELEASES}/stats_player/stats_player_week_{season}.csv.gz"


def game_rows(gzipped_games: bytes, today: date) -> list[tuple]:
    """Every `nfl.game` row in the schedule file, which holds every season.

    Raises:
      ValueError: A season from 1999 to `today`'s has no game, so the file is cut short and
        would replace the whole table with less than it holds.
    """
    rows = GAME.rows(nfl.csv_records(gzipped_games))
    season = GAME.column_names.index("season")
    missing = nfl.missing_seasons({row[season] for row in rows}, today)
    if missing:
        raise ValueError(f"the schedule file holds no game of seasons {missing}")
    return rows


def roster_rows(gzipped_roster: bytes) -> list[tuple]:
    """Every `nfl.roster` row in one season's roster file."""
    return ROSTER.rows(nfl.csv_records(gzipped_roster))


def player_week_rows(gzipped_stats: bytes) -> list[tuple]:
    """Every `nfl.player_week` row in one season's player-stats file."""
    return PLAYER_WEEK.rows(nfl.csv_records(gzipped_stats))


def play_rows(gzipped_plays: bytes) -> list[tuple]:
    """Every `nfl.play` row in one season's play-by-play file."""
    return PLAY.rows(nfl.csv_records(gzipped_plays))


def season_tables(
    season: int, download: Callable[[str], bytes] = nfl.download
) -> Iterator[tuple[Table, list[tuple]]]:
    """Each season-partitioned table with its rows for one season, the play-by-play last.

    Each table's file is downloaded and parsed only when the caller asks for it, so a caller
    that writes each table before the next holds one table's rows at a time.

    Args:
      season: The season loaded.
      download: Reads a release asset's bytes by its URL.
    """
    yield ROSTER, roster_rows(download(roster_url(season)))
    yield PLAYER_WEEK, player_week_rows(download(player_week_url(season)))
    yield PLAY, play_rows(download(play_url(season)))


def _week_problems(where: str, row: Mapping) -> list[str]:
    if row["week"] is None or not 1 <= row["week"] <= LAST_WEEK:
        return [f"{where}: week {row['week']} outside 1-{LAST_WEEK}"]
    return []


def quality_problems(
    day: date,
    games: Sequence[Mapping],
    rosters: Sequence[Mapping],
    player_weeks: Sequence[Mapping],
    plays: Sequence[Mapping],
) -> list[str]:
    """Every reason one season's loaded tables are not trustworthy; empty when they are.

    `day` is the day the load ran for, which names the check's record. Every season nflverse
    holds has a schedule, rosters and at least one week of games, so an empty table means the
    read failed.
    """
    problems = [
        f"{day}: {table.name} loaded no rows for the season"
        for table, rows in zip(
            TABLES, (games, rosters, player_weeks, plays), strict=True
        )
        if not rows
    ]
    for game in games:
        where = f"{day}: game {game['game_id']}"
        problems += _week_problems(where, game)
        if game["game_type"] not in GAME_TYPES:
            problems.append(f"{where}: game type {game['game_type']}")
    for row in player_weeks:
        where = f"{day}: {row['season']} week {row['week']} {row['player_id']}"
        problems += _week_problems(where, row)
        if row["season_type"] not in SEASON_TYPES:
            problems.append(f"{where}: season type {row['season_type']}")
        ppr = row["fantasy_points_ppr"]
        if ppr is not None and not PPR_BOUNDS[0] <= ppr <= PPR_BOUNDS[1]:
            problems.append(f"{where}: {ppr} PPR points")
    for play in plays:
        where = f"{day}: play {play['game_id']} {play['play_id']}"
        problems += _week_problems(where, play)
        if play["season_type"] not in SEASON_TYPES:
            problems.append(f"{where}: season type {play['season_type']}")
        epa = play["epa"]
        if epa is not None and not EPA_BOUNDS[0] <= epa <= EPA_BOUNDS[1]:
            problems.append(f"{where}: EPA {epa}")
    return problems
