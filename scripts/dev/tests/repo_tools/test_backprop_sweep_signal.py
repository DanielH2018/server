from datetime import UTC, datetime

from dev.backprop_lib import sweep_signal
from dev.backprop_lib.sweep_signal import Failure, SweepRun
from lib import yaml_fast
from lib.json_types import JsonValue, as_object
from lib.repo_paths import REPO

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()
DAY = 86400.0


def _fail(n, path="tests/a/test_x.py"):
    return Failure(f"tests/a/test_{n}.py::test_it", path, 10, "AssertionError")


def _run(run_id, days_ago, failures=(), failed=True):
    return SweepRun(run_id, NOW - DAY * days_ago, failed, tuple(failures))


def test_tests_that_fail_in_one_shared_helper_on_two_nights_are_one_gap_at_the_helper():
    helper = "tests/a/_audit.py"
    runs = [
        _run(1, 1, [_fail(0, helper), _fail(1, helper)]),
        _run(2, 2, [_fail(2, helper)]),
    ]
    gaps = sweep_signal.find_gaps(runs, NOW)
    assert [(g.name, g.count, g.cite) for g in gaps] == [(helper, 2, helper)]


def test_a_failure_on_one_night_is_not_a_gap():
    runs = [_run(1, 1, [_fail(0)]), _run(2, 2, failed=False)]
    assert sweep_signal.find_gaps(runs, NOW) == []


def test_runs_that_fail_with_no_test_named_are_a_gap_against_the_workflow():
    gaps = sweep_signal.find_gaps([_run(1, 1), _run(2, 2)], NOW)
    assert [(g.name, g.cite) for g in gaps] == [
        (sweep_signal.UNATTRIBUTED, sweep_signal.WORKFLOW)
    ]


def test_runs_older_than_the_window_are_not_counted():
    runs = [_run(1, 1, [_fail(0)]), _run(2, 8, [_fail(0)])]
    assert sweep_signal.find_gaps(runs, NOW) == []


def test_a_file_fixed_before_a_green_run_is_not_a_gap():
    runs = [_run(1, 1, failed=False), _run(2, 2, [_fail(0)]), _run(3, 3, [_fail(0)])]
    assert sweep_signal.find_gaps(runs, NOW) == []


def test_a_cancelled_run_is_not_read_as_green():
    stamp = datetime.fromtimestamp(NOW - DAY, UTC).isoformat()
    doc: JsonValue = {
        "workflow_runs": [
            {"id": 1, "created_at": stamp, "conclusion": "cancelled"},
            {"id": 2, "created_at": stamp, "conclusion": "failure"},
        ],
        "jobs": [],
    }
    runs = sweep_signal.read_runs(NOW, api=lambda path: doc)
    assert [(r.run_id, r.failed) for r in runs] == [(2, True)]


def _jobs_doc(sweep: str, checks: str) -> JsonValue:
    stamp = datetime.fromtimestamp(NOW - DAY, UTC).isoformat()
    return {
        "workflow_runs": [{"id": 3, "created_at": stamp, "conclusion": "failure"}],
        "jobs": [
            {"id": 30, "name": sweep_signal.SWEEP_JOB, "conclusion": sweep},
            {"id": 31, "name": "kit stamp and duplicated blocks", "conclusion": checks},
        ],
    }


def test_a_run_red_only_in_its_checks_job_reads_as_a_green_night():
    doc = _jobs_doc("success", "failure")
    runs = sweep_signal.read_runs(NOW, api=lambda path: doc)
    assert [(r.run_id, r.failed) for r in runs] == [(3, False)]


def test_a_run_whose_sweep_job_failed_reads_as_a_failed_night():
    doc = _jobs_doc("failure", "success")
    runs = sweep_signal.read_runs(
        NOW, api=lambda path: [] if "annotations" in path else doc
    )
    assert [(r.run_id, r.failed) for r in runs] == [(3, True)]


def test_the_sweep_job_name_is_the_workflows():
    wf = as_object(
        yaml_fast.safe_load((REPO / sweep_signal.WORKFLOW).read_text()), "wf"
    )
    sweep = as_object(as_object(wf["jobs"], "jobs")["sweep"], "sweep")
    assert sweep["name"] == sweep_signal.SWEEP_JOB
