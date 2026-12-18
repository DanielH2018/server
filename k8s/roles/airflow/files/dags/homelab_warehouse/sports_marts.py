"""The sports marts dbt builds: the command the sports_dbt DAG runs, its profile and its check.

The dbt project is `k8s/roles/airflow/files/dbt/`, which the `sports` image holds at
`PROJECT_DIR` beside dbt's own venv. dbt writes its target and logs under /tmp, because a task
pod's root filesystem is read-only.
"""

from collections.abc import Mapping, Sequence
from datetime import date

PROJECT_DIR = "/opt/sports-dbt"
BUILD = (
    "/opt/dbt/bin/dbt",
    "build",
    "--project-dir",
    PROJECT_DIR,
    "--profiles-dir",
    PROJECT_DIR,
    "--target-path",
    "/tmp/dbt/target",
    "--log-path",
    "/tmp/dbt/logs",
)
TEAM_WEEK = "nfl_mart.team_week_epa"


def profile_env(
    host: str, port: int, user: str, password: str, dbname: str
) -> dict[str, str]:
    """The env the project's `profiles.yml` reads its connection from."""
    return {
        "SPORTS_DB_HOST": host,
        "SPORTS_DB_PORT": str(port),
        "SPORTS_DB_USER": user,
        "SPORTS_DB_PASSWORD": password,
        "SPORTS_DB_NAME": dbname,
    }


def quality_problems(day: date, team_weeks: Sequence[Mapping]) -> list[str]:
    """Why the current season's team weeks are not trustworthy; empty when they are.

    `day` names the check's record. dbt's own tests cover each row, so this finds only a
    season the build left empty, which they cannot see.
    """
    if not team_weeks:
        return [f"{TEAM_WEEK} holds no team week of the current season on {day}"]
    return []
