"""The sports marts' dbt profile, what starts the sports_dbt DAG and the check that records its pass."""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dags.homelab_warehouse import sports_marts as marts

DAY = date(2026, 12, 19)
DAGS = Path(__file__).parents[1] / "files/dags"


@dataclass
class Store:
    host: str
    port: int
    login: str
    password: str
    schema: str


def test_a_season_with_team_weeks_is_clean_and_an_empty_one_is_flagged():
    week = {"season": 2026, "week": 1, "team": "PIT", "off_plays": 60}

    assert marts.quality_problems(DAY, [week]) == []
    assert marts.quality_problems(DAY, []) == [
        "nfl_mart.team_week_epa holds no team week of the current season on 2026-12-19"
    ]


def test_a_build_runs_dbt_with_the_stores_profile_and_fails_on_dbts_exit():
    runs = []
    conn = Store(
        host="sports-db",
        port=5432,
        login="sports_writer",
        password="pw",
        schema="sports",
    )

    marts.build(conn, run=lambda argv, **kw: runs.append((argv, kw)))

    (argv, kwargs) = runs[0]
    assert argv == list(marts.BUILD)
    assert kwargs["check"] is True
    assert (
        kwargs["env"].items()
        >= {
            "SPORTS_DB_HOST": "sports-db",
            "SPORTS_DB_PORT": "5432",
            "SPORTS_DB_NAME": "sports",
        }.items()
    )


def test_the_dbt_build_starts_on_the_last_loads_asset_alone():
    outlet = re.search(r"outlets=\[(\w+)\]", (DAGS / "nfl_pbp.py").read_text())
    schedule = re.search(
        r"^\s*schedule=(.+),$", (DAGS / "sports_dbt.py").read_text(), re.M
    )

    assert outlet and schedule
    assert schedule[1] == outlet[1]
