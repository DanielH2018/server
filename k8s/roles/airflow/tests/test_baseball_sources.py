"""The Lahman and Chadwick parses and their check, against the sources' recorded files.

Each fixture was downloaded on 2026-12-18. The two `lahman_share_page*` files keep the file
entries and the page count of the two pages of SABR's Box share for the 2025 release, and drop
the rest of each page. The Lahman CSVs are that release's files cut to a few players, with the
byte-order mark `People.csv` and `Teams.csv` open with kept. The register file is the first 40
rows of the Chadwick register's `people-0.csv`.
"""

import codecs
from datetime import date
from pathlib import Path

import pytest

from dags.homelab_warehouse import baseball_sources as bs
from dags.homelab_warehouse.sports_tables import Table

FIXTURES = Path(__file__).parent / "fixtures"
DAY = date(2026, 12, 18)
PAGES = {
    bs.share_page_url(page): (
        FIXTURES / f"lahman_share_page{page}_2026-12-18.html"
    ).read_bytes()
    for page in (1, 2)
}
LAHMAN_IDS = {
    "People.csv": "f_2084263017537",
    "Teams.csv": "f_2084266946255",
    "Batting.csv": "f_2084272468053",
    "Pitching.csv": "f_2084261668691",
}
LAHMAN_FILES = {
    bs.lahman_file_url(file_id): (
        FIXTURES / f"lahman_{name.removesuffix('.csv')}_2026-12-18.csv"
    ).read_bytes()
    for name, file_id in LAHMAN_IDS.items()
}
REGISTER_FILE = (FIXTURES / "chadwick_people-0_2026-12-18.csv").read_bytes()


def as_dicts(table: Table, rows) -> list[dict]:
    return [dict(zip(table.column_names, row, strict=True)) for row in rows]


def loaded() -> dict[str, list[dict]]:
    return {
        table.name: as_dicts(table, rows)
        for table, rows in bs.lahman_tables((PAGES | LAHMAN_FILES).__getitem__)
    }


def test_the_share_names_each_files_id_across_both_pages():
    ids = bs.lahman_file_ids(PAGES.__getitem__)

    assert len(ids) == 28
    assert ids.items() >= LAHMAN_IDS.items()
    assert ids["AllstarFull.csv"] == "f_2084259592081"


def test_a_page_with_no_page_count_is_refused():
    with pytest.raises(ValueError, match="no page count"):
        bs.shared_files("<html>Box is down for maintenance</html>")


def test_each_lahman_table_loads_typed_rows_past_the_byte_order_mark():
    marked = [
        url for url, data in LAHMAN_FILES.items() if data.startswith(codecs.BOM_UTF8)
    ]

    tables = loaded()

    assert sorted(marked) == sorted(
        bs.lahman_file_url(LAHMAN_IDS[name]) for name in ("People.csv", "Teams.csv")
    )
    assert list(tables) == [
        "lahman.people",
        "lahman.teams",
        "lahman.batting",
        "lahman.pitching",
    ]
    aaron = next(p for p in tables["lahman.people"] if p["player_id"] == "aaronha01")
    assert aaron == aaron | {
        "name_first": "Hank",
        "birth_year": 1934,
        "debut": date(1954, 4, 13),
        "bbref_id": "aaronha01",
        "retro_id": "aaroh101",
    }
    braves = next(t for t in tables["lahman.teams"] if t["team_id"] == "ATL")
    assert braves == braves | {"season": 2025, "league_id": "NL", "franch_id": "ATL"}
    assert isinstance(braves["era"], float) and braves["w"] + braves["l"] == braves["g"]
    homers = sum(
        b["hr"] for b in tables["lahman.batting"] if b["player_id"] == "aaronha01"
    )
    assert homers == 755


def test_a_share_missing_a_tables_file_is_refused_by_name():
    pages = {
        url: page.replace(b'"name":"Batting.csv"', b'"name":"Batting2027.csv"')
        for url, page in PAGES.items()
    }

    with pytest.raises(ValueError, match=r"lists no Batting\.csv"):
        list(bs.lahman_tables((pages | LAHMAN_FILES).__getitem__))


def test_a_release_that_drops_a_field_fails_the_load_naming_it():
    teams_url = bs.lahman_file_url(LAHMAN_IDS["Teams.csv"])
    files = LAHMAN_FILES | {
        teams_url: LAHMAN_FILES[teams_url].replace(b",teamIDBR,", b",teamIDbbref,")
    }

    with pytest.raises(KeyError, match="teamIDBR"):
        list(bs.lahman_tables((PAGES | files).__getitem__))


def test_the_register_keeps_only_people_with_a_major_league_era_id():
    rows = as_dicts(bs.REGISTER, bs.register_rows([REGISTER_FILE]))

    assert len(rows) == 13
    assert all(any(row[key] for key in bs.REGISTER_KEYS) for row in rows)
    assert {row["key_mlbam"] for row in rows} >= {472542}


def test_a_table_with_no_season_is_created_with_no_season_index():
    (create,) = bs.PEOPLE.ddl

    assert create.endswith("retro_id text, PRIMARY KEY (player_id))")
    assert bs.TEAMS.ddl[1] == (
        "CREATE INDEX IF NOT EXISTS teams_season ON lahman.teams (season)"
    )


def snapshot(newest: int = 2025) -> tuple[list[dict], list[dict], list[dict]]:
    teams = [{"season": season} for season in range(bs.FIRST_SEASON, newest + 1)]
    people = [{"bbref_id": f"p{n}", "retro_id": None} for n in range(9)] + [
        {"bbref_id": None, "retro_id": "r9"}
    ]
    register = [{"key_bbref": f"p{n}", "key_retro": None} for n in range(9)] + [
        {"key_bbref": None, "key_retro": "r9"}
    ]
    return teams, people, register


def test_a_whole_recent_snapshot_whose_people_reach_the_register_passes():
    assert bs.quality_problems(DAY, *snapshot()) == []


def test_a_snapshot_with_a_gap_a_stale_season_or_unlinked_people_fails():
    teams, people, register = snapshot(newest=2023)
    gappy = [team for team in teams if team["season"] != 1918]
    unlinked = [{"bbref_id": "x", "retro_id": "y"}] * 2 + people

    assert bs.quality_problems(DAY, gappy, unlinked, register) == [
        "2026-12-18: lahman.teams holds no teams for [1918]",
        "2026-12-18: the newest Lahman season is 2023",
        "2026-12-18: 83% of Lahman people reach the register, below 90%",
    ]
    assert bs.quality_problems(DAY, [], [], []) == [
        "2026-12-18: lahman.teams holds no rows",
        "2026-12-18: lahman.people holds no rows",
        "2026-12-18: chadwick.people holds no rows",
    ]
