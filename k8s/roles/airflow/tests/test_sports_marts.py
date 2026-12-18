"""The sports marts' dbt profile and the check that records the sports_dbt DAG's pass."""

import re
from datetime import date
from pathlib import Path

from dags.homelab_warehouse import sports_marts as marts

PROFILES = Path(__file__).parents[1] / "files/dbt/profiles.yml"
DAY = date(2026, 12, 19)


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
