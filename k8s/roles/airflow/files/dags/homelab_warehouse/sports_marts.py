"""The sports marts dbt builds: the two builds the sports DAGs run, their profile and a check.

The dbt project is `k8s/roles/airflow/files/dbt/`, which the `sports` image holds at
`PROJECT_DIR` beside dbt's own venv. dbt writes its target and logs under /tmp, because a task
pod's root filesystem is read-only.

`dbt build` exits non-zero when any node fails, so each sport's models build in their own
invocation: `sports_dbt` runs `NFL_BUILD` and `baseball_history` runs `BASEBALL_BUILD`, and a
baseball failure fails only `baseball_history`. The project tags every baseball model
`BASEBALL_TAG`.
"""

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Protocol

PROJECT_DIR = "/opt/sports-dbt"
BASEBALL_TAG = "baseball"
_BUILD = (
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
NFL_BUILD = (*_BUILD, "--exclude", f"tag:{BASEBALL_TAG}")
BASEBALL_BUILD = (*_BUILD, "--select", f"tag:{BASEBALL_TAG}")
TEAM_WEEK = "nfl_mart.team_week_epa"


class Connection(Protocol):
    """The fields of an Airflow connection that the profile reads."""

    host: str
    port: int
    login: str
    password: str
    schema: str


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


def build(
    command: Sequence[str],
    conn: Connection,
    run: Callable[..., object] = subprocess.run,
) -> None:
    """Run one dbt build against the store `conn` names.

    Args:
      command: `NFL_BUILD` or `BASEBALL_BUILD`.
      conn: The Airflow connection to sports-db.
      run: Runs the command; `subprocess.run`.

    Raises:
      subprocess.CalledProcessError: dbt exited non-zero, as it does when any node fails.
    """
    profile = profile_env(conn.host, conn.port, conn.login, conn.password, conn.schema)
    run(list(command), env={**os.environ, **profile}, check=True)


def quality_problems(day: date, team_weeks: Sequence[Mapping]) -> list[str]:
    """Why the current season's team weeks are not trustworthy; empty when they are.

    `day` names the check's record. dbt's own tests cover each row, so this finds only a
    season the build left empty, which they cannot see.
    """
    if not team_weeks:
        return [f"{TEAM_WEEK} holds no team week of the current season on {day}"]
    return []
