"""The window's GitHub Actions runs: the tool's read of them, and the replay's use of them.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_actions.py
"""

import json
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest

from deploy_tools import land_replay
from deploy_tools.land_lib.options import CI_TIMEOUT_S
from deploy_tools.land_lib.sim import jobs, simulator
from deploy_tools.land_lib.sim.records import Ask, Landing
from lib.exit_codes import TEMP_FAIL


def _run_line(name: str, started: str, updated: str, run_id: int = 1) -> str:
    return json.dumps(
        {"id": run_id, "name": name, "run_started_at": started, "updated_at": updated}
    )


def _job_line(created: str, completed: str | None) -> str:
    return json.dumps({"created_at": created, "completed_at": completed})


def _no_jobs(run_id: int) -> list[str]:
    return []


# The hours `read_actions` reads for a window that starts and ends at one moment.
HOURS_READ = (land_replay.ACTIONS_LEAD_S + 2 * land_replay.TAIL_S) // 3600


def test_an_actions_run_reads_as_its_span_and_whether_it_is_ci():
    line = _run_line("CI", "2026-12-03T13:00:00Z", "2026-12-03T13:05:00Z")
    start = datetime(2026, 12, 3, 13, tzinfo=UTC).timestamp()
    run = land_replay.actions_run(line, _no_jobs)
    assert run == jobs.ActionsRun(start, start + 300, ci=True)
    other = _run_line("promote", "2026-12-03T13:00:00Z", "2026-12-03T13:00:10Z")
    assert land_replay.actions_run(other, _no_jobs).ci is False


def test_a_ci_run_past_its_fanout_carries_its_jobs_spans():
    line = _run_line("CI", "2026-12-03T13:00:00Z", "2026-12-03T14:00:00Z", 48567552405)
    read = []

    def job_lines(run_id: int) -> list[str]:
        read.append(run_id)
        return [
            _job_line("2026-12-03T13:00:00Z", "2026-12-03T13:01:00Z"),
            _job_line("2026-12-03T13:02:00Z", None),
        ]

    start = datetime(2026, 12, 3, 13, tzinfo=UTC).timestamp()
    run = land_replay.actions_run(line, job_lines)
    assert read == [48567552405]
    assert run.job_spans == ((start, start + 60), (start + 120, start + 3600))


def test_jobs_are_read_only_for_a_ci_run_past_its_fanout():
    read = []

    def job_lines(run_id: int) -> list[str]:
        read.append(run_id)
        return []

    young = _run_line("CI", "2026-12-03T13:00:00Z", "2026-12-03T13:02:00Z", 1)
    other = _run_line("promote", "2026-12-03T13:00:00Z", "2026-12-03T14:00:00Z", 2)
    land_replay.actions_run(young, job_lines)
    land_replay.actions_run(other, job_lines)
    assert read == []


def test_the_actions_runs_are_read_an_hour_at_a_time_from_before_the_context():
    since = datetime(2026, 12, 3, 12, tzinfo=UTC)
    asked = []

    def query(start: datetime, end: datetime) -> list[str]:
        asked.append((start, end))
        return []

    land_replay.read_actions(since, since, query, _no_jobs)
    assert len(asked) == HOURS_READ
    lead = land_replay.TAIL_S + land_replay.ACTIONS_LEAD_S
    assert asked[0][0] == since - timedelta(seconds=lead)
    assert all(a[1] == b[0] for a, b in pairwise(asked))


def test_an_hour_that_fills_githubs_limit_is_refused():
    since = datetime(2026, 12, 3, tzinfo=UTC)
    line = _run_line("CI", "2026-12-03T00:00:00Z", "2026-12-03T00:01:00Z")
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


def test_a_holders_recorded_legs_hold_the_next_grant_back_past_the_typical_shape():
    # Six legs of 10001's recorded run stay open to its end, where the shape holds 5 at 230.
    legs = ((6.0, 290.0),) * 6
    own = jobs.ActionsRun(6.0, 290.0, ci=True, job_spans=legs)
    assert _draft_taken((own,)) == 290


def test_an_outside_runs_recorded_jobs_replace_the_typical_shape():
    # The run's one job ends at 40, so at 230 it holds none where the shape counts 5.
    other = jobs.ActionsRun(35.0, 400.0, ci=True, job_spans=((35.0, 40.0),))
    assert _draft_taken((other,)) == 230


def test_a_holders_rerun_after_its_red_batch_counts_by_the_typical_shape():
    # 10001 takes at T and stacks 10002, which never merges, so 10001 runs alone again
    # from T + 300. 10002 reaches merge_timeout at T + 100 and leaves the line, which 10003
    # joins at T + 320. Only 10001's first run stands for the recorded one, whose six legs
    # stay open.
    t = CI_TIMEOUT_S - 80.0
    landings = [
        Landing("daniel-box", "10000", (Ask(0.0, 0.0, held=t),)),
        Landing(
            "daniel-box",
            "10001",
            (
                Ask(
                    10.0,
                    t - 10.0,
                    held=300.0,
                    draft=True,
                    merged=True,
                    lead=5.0,
                    testing=285.0,
                ),
            ),
        ),
        Landing("daniel-box", "10002", (Ask(20.0, 80.0, draft=True),)),
        Landing(
            "daniel-box",
            "10003",
            (Ask(t + 320.0, 0.0, held=300.0, draft=True, merged=True, testing=290.0),),
        ),
    ]
    recorded = jobs.ActionsRun(
        t + 5.0, t + 290.0, ci=True, job_spans=((t + 5.0, t + 290.0),) * 6
    )
    takes = simulator.replay(landings, CAPPED, (recorded,)).takes
    assert {t.pr: t.taken for t in takes}["10003"] == t + 530.0
