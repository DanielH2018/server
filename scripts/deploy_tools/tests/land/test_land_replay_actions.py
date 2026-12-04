"""The replay tool's read of a window's GitHub Actions runs, with GitHub replaced by a fake.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_actions.py
"""

import json
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from deploy_tools import land_replay
from deploy_tools.land_lib.sim import simulator
from lib.exit_codes import TEMP_FAIL


def _run_line(name: str, branch: str, started: str, updated: str) -> str:
    return json.dumps(
        {
            "name": name,
            "head_branch": branch,
            "run_started_at": started,
            "updated_at": updated,
        }
    )


# The hours `read_actions` reads for a window that starts and ends at one moment.
HOURS_READ = (land_replay.ACTIONS_LEAD_S + land_replay.TAIL_S) // 3600


def test_an_actions_run_reads_as_its_span_and_whether_it_is_ci():
    line = _run_line("CI", "worktree-x", "2026-12-03T13:00:00Z", "2026-12-03T13:05:00Z")
    start = datetime(2026, 12, 3, 13, tzinfo=UTC).timestamp()
    assert land_replay.actions_run(line) == simulator.ActionsRun(
        start, start + 300, ci=True
    )
    other = _run_line(
        "promote", "master", "2026-12-03T13:00:00Z", "2026-12-03T13:00:10Z"
    )
    run = land_replay.actions_run(other)
    assert run is not None
    assert run.ci is False


def test_a_batch_branchs_run_is_left_to_the_replay():
    line = _run_line(
        "CI", "queue/10991", "2026-12-03T13:00:00Z", "2026-12-03T13:05:00Z"
    )
    assert land_replay.actions_run(line) is None


def test_the_actions_runs_are_read_an_hour_at_a_time_from_before_the_window():
    since = datetime(2026, 12, 3, 12, tzinfo=UTC)
    asked = []

    def query(start: datetime, end: datetime) -> list[str]:
        asked.append((start, end))
        return []

    land_replay.read_actions(since, since, query)
    assert len(asked) == HOURS_READ
    assert asked[0][0] == since - timedelta(seconds=land_replay.ACTIONS_LEAD_S)
    assert all(a[1] == b[0] for a, b in pairwise(asked))


def test_an_hour_that_fills_githubs_limit_is_refused():
    since = datetime(2026, 12, 3, tzinfo=UTC)
    line = _run_line("CI", "x", "2026-12-03T00:00:00Z", "2026-12-03T00:01:00Z")
    full = [line] * land_replay.ACTIONS_LIMIT
    with pytest.raises(SystemExit) as stopped:
        land_replay.read_actions(since, since, lambda start, end: full)
    assert stopped.value.code == TEMP_FAIL
    runs = land_replay.read_actions(since, since, lambda start, end: full[1:])
    assert len(runs) == (land_replay.ACTIONS_LIMIT - 1) * HOURS_READ
