"""The NFL player-week parse, the season a run loads and its check, against nflverse's recorded file.

`fixtures/stats_player_week_2026-12-17.csv.gz` is the 2026 `stats_player_week` asset of
nflverse-data's `stats_player` release as downloaded on 2026-12-17, cut to three players'
rows with every column kept: Aaron Rodgers, Jahmyr Gibbs and Jaxon Smith-Njigba, weeks 1-14.
"""

import csv
import gzip
import io
from datetime import date
from pathlib import Path

import pytest

from dags.homelab_warehouse import nfl_stats as nfl

FIXTURE = (
    Path(__file__).parent / "fixtures/stats_player_week_2026-12-17.csv.gz"
).read_bytes()
JSN = "00-0038543"


def as_dicts(rows) -> list[dict]:
    return [dict(zip(nfl.COLUMNS, row, strict=True)) for row in rows]


def edited(**changes: str) -> bytes:
    """The fixture's first row alone, with `changes` written over its fields."""
    reader = csv.DictReader(io.StringIO(gzip.decompress(FIXTURE).decode()))
    record = next(reader) | changes
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=reader.fieldnames or [])
    writer.writeheader()
    writer.writerow(record)
    return gzip.compress(out.getvalue().encode())


def test_a_season_file_gives_one_row_per_player_and_week():
    rows = as_dicts(nfl.player_rows(2026, FIXTURE))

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


def test_an_empty_field_is_null_and_a_missing_display_name_falls_back():
    (row,) = as_dicts(
        nfl.player_rows(
            2026,
            edited(player_display_name="", position="", fantasy_points_ppr=""),
        )
    )

    assert row["player_name"] == "A.Rodgers"
    assert row["position"] is None
    assert row["fantasy_points_ppr"] is None


def test_a_row_of_another_season_is_refused():
    with pytest.raises(ValueError, match="a 2025 row in the 2026 file"):
        nfl.player_rows(2026, edited(season="2025"))


def test_the_download_reads_the_seasons_release_asset():
    opened = []

    def opener(url, timeout):
        opened.append(url)
        return io.BytesIO(FIXTURE)

    assert nfl.download(nfl.season_url(2026), opener=opener) == FIXTURE
    assert opened == [
        "https://github.com/nflverse/nflverse-data/releases/download/stats_player/"
        "stats_player_week_2026.csv.gz"
    ]


@pytest.mark.parametrize(
    ("today", "season"),
    [
        (date(2026, 9, 10), 2025),  # kickoff, a Thursday
        (date(2026, 9, 13), 2025),
        (date(2026, 9, 14), 2026),  # the Monday after
        (date(2026, 12, 17), 2026),
        (date(2027, 2, 14), 2026),  # the playoffs belong to the season they end
        (date(2027, 7, 1), 2026),  # the offseason reloads the season just finished
    ],
)
def test_the_current_season_starts_the_monday_after_kickoff(today, season):
    assert nfl.current_season(today) == season


def test_a_run_loads_the_seasons_asked_for_whatever_the_store_holds():
    today = date(2026, 12, 17)

    assert nfl.seasons_to_load([2000, 1999, 2000], {1999}, today) == [1999, 2000]
    with pytest.raises(ValueError, match=r"\[1998, 2027\] are outside 1999-2026"):
        nfl.seasons_to_load([1998, 2026, 2027], set(), today)


def test_a_scheduled_run_loads_the_current_season_then_every_missing_one_newest_first():
    today = date(2026, 12, 17)
    full = set(range(1999, 2027))

    assert nfl.seasons_to_load([], full, today) == [2026]
    assert nfl.seasons_to_load([], full - {2001, 2010}, today) == [2026, 2010, 2001]
    assert nfl.seasons_to_load([], set(), today) == [2026, *range(2025, 1998, -1)]


def test_a_store_holding_every_season_allows_the_warehouse_copy_to_drop():
    assert nfl.missing_seasons(set(range(1999, 2027)), date(2026, 12, 17)) == []


def test_a_store_missing_a_season_refuses_the_drop_and_names_it():
    full = set(range(1999, 2027))

    assert nfl.missing_seasons(full - {2003}, date(2026, 12, 17)) == [2003]
    assert nfl.missing_seasons(full - {2026}, date(2026, 12, 17)) == [2026]


def test_a_loaded_season_passes_its_check_and_an_empty_or_odd_one_fails():
    day = date(2026, 12, 17)
    rows = as_dicts(nfl.player_rows(2026, FIXTURE))
    odd = dict(rows[0], week=23, fantasy_points_ppr=120.0)

    assert nfl.quality_problems(day, rows) == []
    assert nfl.quality_problems(day, []) == ["2026-12-17: the season loaded no rows"]
    assert nfl.quality_problems(day, [odd]) == [
        "2026-12-17: 2026 week 23 00-0023459: week outside 1-22",
        "2026-12-17: 2026 week 23 00-0023459: 120.0 PPR points",
    ]
