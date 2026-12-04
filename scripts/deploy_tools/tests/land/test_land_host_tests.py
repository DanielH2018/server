"""A draft's host test run: started from the wait for the turn, capped, and logged.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_host_tests.py
"""

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path


from _land_turn_fakes import HEAD, OPEN, land_in_turn, turn_landing
from deploy_tools.land_lib import host_tests, turn
from deploy_tools.land_lib.host_tests import Result, Verdict
from dev.affected_lib.table import Selection

PRIMARY = Path("/primary")


def _started(calls) -> list[tuple]:
    return [args for name, args, _ in calls if name == "host_tests"]


def test_a_draft_waiting_for_the_turn_starts_one_host_run_for_its_head(landing):
    ln, calls = turn_landing(landing, turn=[False, False, False, True])
    land_in_turn(ln)
    assert _started(calls) == [("999", HEAD)]


def test_a_ready_pr_waiting_for_the_turn_starts_no_host_run(landing):
    ln, calls = turn_landing(
        landing, turn=[False, True], start={**OPEN, "isDraft": False}
    )
    land_in_turn(ln)
    assert _started(calls) == []


def test_a_draft_that_takes_the_turn_at_once_starts_no_host_run(landing):
    ln, calls = turn_landing(landing, turn=[True])
    land_in_turn(ln)
    assert _started(calls) == []


def test_a_draft_waiting_off_the_turn_host_starts_no_host_run(landing):
    ln, calls = turn_landing(landing, turn=[False, False, True])
    ln.tools = replace(ln.tools, hostname=lambda: "daniel-server")
    land_in_turn(ln)
    assert _started(calls) == []


def _git(failing: str = ""):
    def git(*args, cwd=None, check=True, timeout=None):
        verb = next(a for a in args if not a.startswith(("-c", "user.")))
        rc = 1 if verb == failing else 0
        return subprocess.CompletedProcess(args, rc, "", f"{verb} broke" if rc else "")

    return git


def _pytest(rc: int, stdout: str):
    return lambda checkout, modules: subprocess.CompletedProcess([], rc, stdout, "")


def _merge(tmp_path, selection, pytest, failing=""):
    return host_tests.merge_and_test(
        "7",
        HEAD,
        tmp_path,
        PRIMARY,
        git=_git(failing),
        selection=lambda checkout: selection,
        pytest=pytest,
    )


def test_a_failing_selection_reads_red_with_its_failed_node_ids(tmp_path):
    out = "FAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed, 3 passed in 2s\n"
    result = _merge(
        tmp_path, Selection(["tests/test_a.py"], False, "1 path"), _pytest(1, out)
    )
    assert result.verdict is Verdict.RED
    assert result.failed == ("tests/test_a.py::test_x",)


def test_a_passing_selection_reads_green(tmp_path):
    result = _merge(
        tmp_path, Selection(["tests/test_a.py"], False, "1 path"), _pytest(0, "")
    )
    assert result.verdict is Verdict.GREEN


def test_a_selection_of_the_whole_census_is_skipped_unrun(tmp_path):
    def never(checkout, modules):
        raise AssertionError("ran pytest")

    result = _merge(tmp_path, Selection(["tests/test_a.py"], True, "no rows"), never)
    assert result.verdict is Verdict.SKIPPED


def test_a_head_that_does_not_merge_onto_master_reads_error(tmp_path):
    result = _merge(tmp_path, Selection([], False, ""), _pytest(0, ""), "merge")
    assert result.verdict is Verdict.ERROR
    assert "git merge failed: merge broke" in result.why


def _run(tmp_path, ci_passed=lambda head: False):
    host_tests.run(
        "7",
        HEAD,
        tmp_path,
        test=lambda pr, head, checkout, primary: Result(Verdict.RED, failed=("t::x",)),
        ci_passed=ci_passed,
        sleep=lambda s: None,
        git=_git(),
    )


def _logged(verdict_record) -> list[dict]:
    path = verdict_record.parent / host_tests.LOG_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_run_logs_its_verdict_beside_the_hosted_one(
    tmp_path, verdict_record, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    _run(tmp_path)
    [entry] = _logged(verdict_record)
    assert (entry["pr"], entry["head"], entry["host"], entry["hosted"]) == (
        "7",
        HEAD,
        "red",
        "red",
    )
    assert entry["failed"] == ["t::x"]


def test_a_run_that_finds_every_slot_held_logs_skipped(tmp_path, verdict_record):
    directory = host_tests.lock_dir()
    held = [turn._lock(str(directory / n)) for n in host_tests.SLOT_NAMES]
    assert None not in held
    try:
        _run(tmp_path)
    finally:
        for fd in filter(None, held):
            os.close(fd)
    [entry] = _logged(verdict_record)
    assert entry["host"] == "skipped"


def test_a_second_run_of_the_same_pr_logs_nothing(tmp_path, verdict_record):
    fd = turn._lock(str(host_tests.lock_dir() / "homelab-host-tests-pr-7.lock"))
    assert fd is not None
    try:
        _run(tmp_path)
    finally:
        os.close(fd)
    assert _logged(verdict_record) == []


def test_a_head_with_no_hosted_verdict_by_the_deadline_logs_none():
    reads = []
    assert host_tests.await_hosted(HEAD, reads.append, sleep=lambda s: None) is None
    assert len(reads) == host_tests.HOSTED_WAIT_S // host_tests.HOSTED_POLL_S
