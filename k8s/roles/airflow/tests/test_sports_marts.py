"""The sports marts' dbt profile and the check that records the sports_dbt DAG's pass."""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml

from dags.homelab_warehouse import sports_marts as marts

PROFILES = Path(__file__).parents[1] / "files/dbt/profiles.yml"
PROJECT = Path(__file__).parents[1] / "files/dbt/dbt_project.yml"
DAY = date(2026, 12, 19)


@dataclass
class Store:
    host: str
    port: int
    login: str
    password: str
    schema: str


def test_the_profile_reads_only_the_env_the_dag_sets():
    read = set(re.findall(r"env_var\('([A-Z_]+)'\)", PROFILES.read_text()))
    profile = marts.profile_env("sports-db", 5432, "sports_writer", "pw", "sports")

    assert "SPORTS_DB_PASSWORD" in read
    assert read == profile.keys()
    assert profile["SPORTS_DB_PORT"] == "5432"


def test_a_season_with_team_weeks_is_clean_and_an_empty_one_is_flagged():
    week = {"season": 2026, "week": 1, "team": "PIT", "off_plays": 60}

    assert marts.quality_problems(DAY, [week]) == []
    assert marts.quality_problems(DAY, []) == [
        "nfl_mart.team_week_epa holds no team week of the current season on 2026-12-19"
    ]


def test_the_nfl_build_excludes_exactly_the_tag_every_baseball_directory_carries():
    project = yaml.safe_load(PROJECT.read_text())["models"]["sports"]
    tags = {
        layer: project[layer]["baseball"]["+tags"] for layer in ("staging", "marts")
    }

    assert tags == {"staging": ["baseball"], "marts": ["baseball"]}
    assert marts.NFL_BUILD[-2:] == ("--exclude", f"tag:{marts.BASEBALL_TAG}")
    assert marts.BASEBALL_BUILD[-2:] == ("--select", f"tag:{marts.BASEBALL_TAG}")
    assert marts.NFL_BUILD[:-2] == marts.BASEBALL_BUILD[:-2]


def test_a_build_runs_dbt_with_the_stores_profile_and_fails_on_dbts_exit():
    runs = []
    conn = Store(
        host="sports-db",
        port=5432,
        login="sports_writer",
        password="pw",
        schema="sports",
    )

    marts.build(
        marts.BASEBALL_BUILD, conn, run=lambda argv, **kw: runs.append((argv, kw))
    )

    (argv, kwargs) = runs[0]
    assert argv == list(marts.BASEBALL_BUILD)
    assert kwargs["check"] is True
    assert (
        kwargs["env"].items()
        >= {
            "SPORTS_DB_HOST": "sports-db",
            "SPORTS_DB_PORT": "5432",
            "SPORTS_DB_NAME": "sports",
        }.items()
    )
