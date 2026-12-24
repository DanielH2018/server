"""The slot-seconds, queue waits and pytest-leg setup `ci_slot_cost.py` reads off a run's jobs."""

import subprocess

import pytest
from lib.json_types import JsonValue

from dev.ci_slot_cost import (
    NO_STEP,
    FamilyCost,
    Job,
    Place,
    chain,
    empty_leg_line,
    head_line,
    main,
    p90,
    read_jobs,
    recent_runs,
    run_cost,
)

SHA = "0123456789abcdef0123456789abcdef01234567"


def _at(seconds: int) -> str:
    return f"2026-11-14T12:{seconds // 60:02d}:{seconds % 60:02d}Z"


def _step(name: str, began: int, ended: int, conclusion: str = "success") -> dict:
    return {
        "name": name,
        "conclusion": conclusion,
        "started_at": _at(began),
        "completed_at": _at(ended),
    }


def _job(name, created, started, completed, conclusion="success", steps=()):
    return {
        "name": name,
        "conclusion": conclusion,
        "created_at": _at(created),
        "started_at": _at(started),
        "completed_at": _at(completed),
        "steps": list(steps),
    }


def _cost(rows: list[dict]):
    return run_cost([Job.from_row(row) for row in rows])


def _leg(shard: int, created: int, started: int, suite: tuple[int, int]) -> dict:
    return _job(
        f"pytest (shard {shard})",
        created,
        started,
        suite[1] + 2,
        steps=[
            _step("Run actions/checkout@v7.0.1", started, started + 6),
            _step(
                f"Run DanielH2018/server/.github/actions/setup@{SHA}",
                started + 6,
                suite[0],
            ),
            _step("Run the test suite", *suite),
        ],
    )


def test_a_jobs_wait_runs_from_its_creation_and_a_skipped_job_holds_no_slot():
    cost = _cost(
        [
            _job("prove the pushed tree was tested", 0, 2, 10),
            _job("host_packages_bootstrap (24.04, 3.12)", 10, 70, 370),
            _job("host_packages_bootstrap (26.04, 3.14)", 10, 30, 330),
            # The API stamps a skipped job as finishing before it started.
            _job("hooks (lint)", 10, 10, 9, conclusion="skipped"),
        ]
    )

    assert cost.jobs == 3
    assert cost.slot_s == 8 + 300 + 300
    assert sorted(cost.waits) == [2, 20, 60]
    assert cost.families["host_packages_bootstrap"] == FamilyCost(
        jobs=2, slot_s=600, wait_median_s=40
    )
    assert "hooks" not in cost.families


def test_a_job_carried_over_from_an_earlier_attempt_keeps_its_slot_seconds_but_has_no_wait():
    cost = _cost(
        [
            _job("pytest (shard 1)", 100, 10, 70),
            _job("pytest (shard 2)", 100, 130, 190),
            _job("hooks (lint)", 100, 5, 65),
        ]
    )

    assert cost.jobs == 3
    assert cost.slot_s == 180
    assert cost.waits == [30]
    assert cost.families["pytest"].wait_median_s == 30
    assert cost.families["hooks"].wait_median_s is None
    assert head_line(1, cost).endswith("queue wait p50 30s, p90 30s")


def test_a_legs_setup_is_its_span_outside_the_suite_step_with_action_shas_folded():
    cost = _cost([_leg(1, 0, 5, (20, 140)), _leg(2, 0, 9, (30, 150))])

    # Leg 1 holds its runner 5..142 and its suite 20..140; leg 2 holds 9..152, suite 30..150.
    # Leg 2's steps end at 150, so its last 2s belong to no step.
    assert cost.leg_outside_s == [17, 23]
    assert cost.leg_steps[1] == {
        "Run actions/checkout@v7.0.1": 6,
        "Run DanielH2018/server/.github/actions/setup": 15,
        NO_STEP: 2,
    }
    assert cost.families["pytest"].jobs == 2


def _empty_leg(
    shard: int, created: int, started: int, completed: int, conclusion="success"
) -> dict:
    return _job(
        f"pytest (shard {shard})",
        created,
        started,
        completed,
        conclusion,
        steps=[
            _step("Run actions/checkout@v7.0.1", started, started + 6),
            _step("Select this shard's test files", started + 6, completed - 1),
            # The API stamps a skipped step with equal start and end times.
            _step("Run the test suite", completed, completed, conclusion="skipped"),
        ],
    )


def test_an_empty_leg_is_counted_apart_and_kept_out_of_the_setup_median():
    selected = _cost(
        [
            _leg(1, 0, 5, (20, 140)),
            _empty_leg(2, 0, 10, 40),
            _empty_leg(3, 0, 20, 50),
            _empty_leg(4, 0, 20, 50, conclusion="failure"),
        ]
    )
    full = _cost([_leg(1, 0, 5, (20, 140))])

    assert selected.leg_outside_s == [17]
    assert selected.empty_legs_s == [30, 30]
    assert empty_leg_line([selected, full]) == (
        "empty pytest legs: 2 in 1 of 2 run(s), 60 slot-seconds"
    )
    assert empty_leg_line([full]) == "empty pytest legs: none in 1 run(s)"


def test_the_p90_interpolates_between_ranks_and_takes_a_single_value_as_is():
    assert p90([float(n) for n in range(1, 11)]) == pytest.approx(9.1)
    assert p90([42.0]) == 42.0


def test_the_head_line_carries_slot_seconds_and_both_quantiles():
    cost = _cost([_job(f"pytest (shard {n})", 0, n, n + 100) for n in range(1, 11)])

    assert head_line(7, cost) == (
        "run 7: 10 jobs, 1000 slot-seconds, queue wait p50 6s, p90 9s"
    )


def _fake_gh(runs: dict[int, list[dict]], listed: list | None = None):
    def gh_json(*args: str) -> JsonValue:
        if args[:2] == ("run", "list"):
            if listed is not None:
                listed.append(args)
            limit = int(args[args.index("--limit") + 1])
            listed_runs: list[JsonValue] = [{"databaseId": run_id} for run_id in runs]
            return listed_runs[:limit]
        run_id = int(args[1].split("/runs/")[1].split("/")[0])
        jobs: list[JsonValue] = list(runs[run_id])
        return {"jobs": jobs}

    return gh_json


def test_recent_runs_skip_a_run_whose_pytest_legs_were_all_skipped():
    leg = _leg(1, 0, 5, (20, 140))
    skipped = _job("pytest (shard 1)", 0, 0, 0, conclusion="skipped")
    gh_json = _fake_gh({3: [leg], 2: [skipped], 1: [leg]})

    assert list(recent_runs(2, gh_json=gh_json)) == [3, 1]
    with pytest.raises(
        RuntimeError, match="2 of the newest 3 green master runs ran pytest"
    ):
        recent_runs(3, gh_json=gh_json)


def test_recent_runs_find_twenty_when_one_listed_run_in_four_ran_pytest():
    leg = _leg(1, 0, 5, (20, 140))
    skipped = _job("pytest (shard 1)", 0, 0, 0, conclusion="skipped")
    runs = {n: [skipped] if n % 4 else [leg] for n in range(400, 0, -1)}

    assert len(recent_runs(20, gh_json=_fake_gh(runs))) == 20


def test_recent_pull_request_runs_are_listed_on_any_branch():
    listed: list = []
    gh_json = _fake_gh({1: [_leg(1, 0, 5, (20, 140))]}, listed)

    assert list(recent_runs(1, pull_requests=True, gh_json=gh_json)) == [1]
    command = " ".join(listed[0])
    assert "--event pull_request" in command
    assert "--branch" not in command


def _failing_gh(failures: int):
    calls: list = []

    def gh_json(*args: str) -> JsonValue:
        calls.append(args)
        if len(calls) <= failures:
            raise subprocess.CalledProcessError(
                1, ["gh", *args], stderr="gh: HTTP 403\nsecondary rate limit\n"
            )
        return {"jobs": []}

    return gh_json, calls


def test_a_failed_jobs_fetch_is_retried_once():
    gh_json, calls = _failing_gh(1)

    assert read_jobs(7, gh_json, retry_pause=0) == []
    assert len(calls) == 2


def test_two_failed_jobs_fetches_name_the_run_and_the_stderr_line():
    gh_json, _ = _failing_gh(2)

    with pytest.raises(RuntimeError, match="run 7: secondary rate limit"):
        read_jobs(7, gh_json, retry_pause=0)


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (["7"], "the jobs of run 7"),
        (["--recent", "1"], "the run list"),
    ],
)
def test_a_failing_gh_prints_one_stderr_line_and_exits_1(argv, named, capsys):
    gh_json, _ = _failing_gh(2)

    assert main(argv, gh_json, retry_pause=0) == 1
    err = capsys.readouterr().err
    assert err == f"ci_slot_cost: gh could not read {named}: secondary rate limit\n"


# `gate` needs both legs, and `leg` needs `plan`. `hooks` starts first and ends before the slow leg.
def _gated_run(slow_leg_ends: int) -> list[dict]:
    return [
        _job("plan", 0, 4, 10),
        _job("hooks", 0, 5, 200),
        _job("skipped", 0, 0, 0, conclusion="skipped"),
        _job("leg (1)", 10, 15, 100),
        _job("leg (2)", 10, 20, slow_leg_ends),
        _job("gate", max(200, slow_leg_ends), 305, 310),
    ]


def test_the_chain_names_the_jobs_the_gate_waited_for_and_none_beside_them():
    slow_leg, slow_hooks = (
        [Job.from_row(row) for row in _gated_run(ends)] for ends in (300, 150)
    )

    places = chain([slow_leg, slow_hooks, []])

    assert places == {
        "plan": Place(runs=2, start_s=4, end_s=10, critical=1),
        "hooks": Place(runs=2, start_s=5, end_s=200, critical=1),
        "leg": Place(runs=2, start_s=15, end_s=225, critical=1),
        "gate": Place(runs=2, start_s=305, end_s=310, critical=2),
    }


def test_the_chain_view_reads_the_named_runs_and_prints_the_same_text_again(capsys):
    argv = ["--chain", "1", "2"]
    gh_json = _fake_gh({1: _gated_run(300), 2: _gated_run(150)})

    printed = []
    for _ in range(2):
        assert main(argv, gh_json) == 0
        printed.append(capsys.readouterr().out)

    assert printed[0] == printed[1]
    head, *rows = printed[0].splitlines()
    assert head == "2 run(s): wall median 310s, p90 310s"
    assert rows[-1] == "  starts   305s  ends   310s  critical in 2 of 2  gate"
    assert len(rows) == 4
