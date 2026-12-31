"""The play-by-play, schedule, roster and player parses and their check, against recorded files.

Each fixture is an nflverse-data release asset as downloaded on 2026-12-18, cut to a few rows
with every column kept: `play_by_play_2026-12-18.csv.gz` holds the first 40 plays of
2026_01_ATL_PIT, `games_2026-12-18.csv.gz` week 1 of 1999 and of 2026 from the all-seasons
schedule, and the two roster files Pittsburgh's quarterbacks of 1999 and 2026.
`stats_player_week_2026-12-17.csv.gz` is the 2026 `stats_player_week` asset as downloaded on
2026-12-17, cut to weeks 1-14 of Aaron Rodgers, Jahmyr Gibbs and Jaxon Smith-Njigba.
"""

import csv
import gzip
import io
from datetime import date
from pathlib import Path

import pytest

from dags.homelab_warehouse import nfl_plays as pbp
from dags.homelab_warehouse.sports_tables import Table

FIXTURES = Path(__file__).parent / "fixtures"
PLAYS = (FIXTURES / "play_by_play_2026-12-18.csv.gz").read_bytes()
GAMES = (FIXTURES / "games_2026-12-18.csv.gz").read_bytes()
STATS = (FIXTURES / "stats_player_week_2026-12-17.csv.gz").read_bytes()
ROSTER_2026 = (FIXTURES / "roster_2026_2026-12-18.csv.gz").read_bytes()
DAY = date(2026, 12, 18)
# The fixture schedule holds 1999 and 2026, so 1999 is the one current season it covers.
IN_1999 = date(2000, 7, 1)
JSN = "00-0038543"


def as_dicts(table: Table, rows) -> list[dict]:
    return [dict(zip(table.column_names, row, strict=True)) for row in rows]


def without(gzipped: bytes, column: str) -> bytes:
    """`gzipped` with `column` dropped from its header and every row."""
    reader = csv.DictReader(io.StringIO(gzip.decompress(gzipped).decode()))
    names = [name for name in reader.fieldnames or [] if name != column]
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=names, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(reader)
    return gzip.compress(out.getvalue().encode())


def test_a_play_by_play_file_gives_one_typed_row_per_play():
    plays = as_dicts(pbp.PLAY, pbp.play_rows(PLAYS))

    assert len(plays) == 40
    play = next(p for p in plays if p["play_id"] == 68)
    assert play == play | {
        "season": 2026,
        "week": 1,
        "season_type": "REG",
        "game_id": "2026_01_ATL_PIT",
        "game_date": date(2026, 9, 13),
        "posteam": "PIT",
        "defteam": "ATL",
        "play_type": "pass",
        "pass": 1,
        "rush": 0,
        "down": 1,
        "description": "(14:54) (Shotgun) 8-A.Rodgers pass incomplete short right.",
        "passer_player_name": "A.Rodgers",
        "epa": pytest.approx(-0.4058, abs=1e-4),
    }
    assert plays[0]["posteam"] is None  # the game's opening row names no offence


def test_every_season_of_games_loads_the_ones_after_the_current_season_too():
    games = as_dicts(pbp.GAME, pbp.game_rows(GAMES, IN_1999))

    assert [g["season"] for g in games].count(1999) == 15
    assert [g["season"] for g in games].count(2026) == 16
    assert games[0] == games[0] | {
        "game_id": "1999_01_MIN_ATL",
        "gameday": date(1999, 9, 12),
        "away_score": 17,
        "home_score": 14,
        "spread_line": -4.0,
        "temp": None,
    }


def test_a_schedule_file_missing_a_season_is_refused():
    with pytest.raises(ValueError, match=r"no game of seasons .2000, 2001"):
        pbp.game_rows(GAMES, DAY)


def test_a_season_file_gives_one_row_per_player_and_week():
    rows = as_dicts(pbp.PLAYER_WEEK, pbp.player_week_rows(STATS))

    assert len(rows) == 35
    week_1 = next(r for r in rows if r["player_id"] == JSN and r["week"] == 1)
    assert week_1 == week_1 | {
        "season": 2026,
        "season_type": "REG",
        "player_name": "Jaxon Smith-Njigba",
        "position": "WR",
        "team": "SEA",
        "opponent_team": "NE",
        "game_id": "2026_01_NE_SEA",
        "receptions": 8,
        "targets": 11,
        "receiving_yards": 122,
        "receiving_tds": 1,
        "fantasy_points_ppr": 26.2,
    }


def test_a_season_loads_the_play_by_play_last():
    files = {
        pbp.roster_url(2026): ROSTER_2026,
        pbp.player_week_url(2026): STATS,
        pbp.play_url(2026): PLAYS,
    }

    tables = [table for table, _ in pbp.season_tables(2026, files.__getitem__)]

    assert tables == [pbp.ROSTER, pbp.PLAYER_WEEK, pbp.PLAY]


def test_a_1999_roster_lacks_three_columns_which_load_as_null():
    old = as_dicts(
        pbp.ROSTER,
        pbp.roster_rows((FIXTURES / "roster_1999_2026-12-18.csv.gz").read_bytes()),
    )
    new = as_dicts(
        pbp.ROSTER,
        pbp.roster_rows((FIXTURES / "roster_2026_2026-12-18.csv.gz").read_bytes()),
    )

    stewart = next(r for r in old if r["full_name"] == "Kordell Stewart")
    assert stewart == stewart | {"jersey_number": 10, "height": 73, "week": None}
    assert stewart["draft_number"] is None and stewart["game_type"] is None
    rodgers = next(r for r in new if r["full_name"] == "Aaron Rodgers")
    assert rodgers == rodgers | {"draft_number": 24, "week": 12, "game_type": "REG"}


def test_a_file_missing_a_column_that_is_not_optional_is_refused():
    with pytest.raises(KeyError, match="epa"):
        pbp.play_rows(without(PLAYS, "epa"))


def test_a_loaded_season_passes_its_check_and_an_empty_or_odd_one_fails():
    games = [
        g
        for g in as_dicts(pbp.GAME, pbp.game_rows(GAMES, IN_1999))
        if g["season"] == 2026
    ]
    rosters = as_dicts(pbp.ROSTER, pbp.roster_rows(ROSTER_2026))
    players = as_dicts(pbp.PLAYER_WEEK, pbp.player_week_rows(STATS))
    plays = as_dicts(pbp.PLAY, pbp.play_rows(PLAYS))
    odd_play = dict(plays[2], week=23, season_type="PRE", epa=31.5)
    odd_player = dict(players[0], week=23, fantasy_points_ppr=120.0)

    assert pbp.quality_problems(DAY, games, rosters, players, plays) == []
    assert pbp.quality_problems(DAY, games, [], [odd_player], [odd_play]) == [
        "2026-12-18: nfl.roster loaded no rows for the season",
        "2026-12-18: 2026 week 23 00-0023459: week 23 outside 1-22",
        "2026-12-18: 2026 week 23 00-0023459: 120.0 PPR points",
        "2026-12-18: play 2026_01_ATL_PIT 68: week 23 outside 1-22",
        "2026-12-18: play 2026_01_ATL_PIT 68: season type PRE",
        "2026-12-18: play 2026_01_ATL_PIT 68: EPA 31.5",
    ]
