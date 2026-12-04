"""The window's GitHub Actions runs: the tool's read of them, and the replay's use of them.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_actions.py
"""

import json
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from deploy_tools import land_replay
from deploy_tools.land_lib.sim import jobs, simulator
from deploy_tools.land_lib.sim.records import Ask, Landing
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
HOURS_READ = (land_replay.ACTIONS_LEAD_S + 2 * land_replay.TAIL_S) // 3600


def test_an_actions_run_reads_as_its_span_and_whether_it_is_ci():
    line = _run_line("CI", "worktree-x", "2026-12-03T13:00:00Z", "2026-12-03T13:05:00Z")
    start = datetime(2026, 12, 3, 13, tzinfo=UTC).timestamp()
    assert land_replay.actions_run(line) == jobs.ActionsRun(start, start + 300, ci=True)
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


def test_the_actions_runs_are_read_an_hour_at_a_time_from_before_the_context():
    since = datetime(2026, 12, 3, 12, tzinfo=UTC)
    asked = []

    def query(start: datetime, end: datetime) -> list[str]:
        asked.append((start, end))
        return []

    land_replay.read_actions(since, since, query)
    assert len(asked) == HOURS_READ
    lead = land_replay.TAIL_S + land_replay.ACTIONS_LEAD_S
    assert asked[0][0] == since - timedelta(seconds=lead)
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


CAPPED = next(p for p in simulator.POLICIES if p.capped)
# 10001 holds the turn alone, testing its own run from 5 to 290; the draft 10002 asks at 20.
LONE_HOLDER = [
    Landing(
        "daniel-box",
        "10001",
        (Ask(0.0, 0.0, held=300.0, draft=True, merged=True, lead=5.0, testing=285.0),),
    ),
    Landing(
        "daniel-box",
        "10002",
        (Ask(20.0, 0.0, held=300.0, draft=True, merged=True, testing=290.0),),
    ),
]


def _draft_taken(actions: tuple[jobs.ActionsRun, ...]) -> float:
    return simulator.replay(LONE_HOLDER, CAPPED, actions).takes[1].taken


def test_a_lone_holders_own_run_counts_once_against_the_next_grant():
    # The replay starts 10001's run itself, so the same run as GitHub lists it is dropped
    # and the draft is granted at 230, as with no Actions run at all.
    own = jobs.ActionsRun(6.0, 290.0, ci=True)
    assert _draft_taken((own,)) == _draft_taken(()) == 230


def test_a_ci_run_that_starts_apart_from_a_holders_testing_still_counts():
    # Beside it the grant waits for the holder's own run to end at 290.
    other = jobs.ActionsRun(35.0, 400.0, ci=True)
    assert _draft_taken((other,)) == 290
