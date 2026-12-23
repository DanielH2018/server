"""A draft's host test run: started from the wait for the turn, capped, and logged.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_host_tests.py
"""

import json
import os
import subprocess
import time
from dataclasses import replace
from pathlib import Path

import pytest

from _land_turn_fakes import HEAD, OPEN, land_in_turn, turn_landing
from deploy_tools.land_lib import host_tests, tools
from deploy_tools.land_lib.host_tests import Result, Verdict
from dev.affected_lib import table as affected_table
from dev.affected_lib.table import Selection
from lib import flock, suite_tables
from lib.git_testing import commit, init_repo
from lib.proc_testing import fake_bin, path_with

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


def test_the_run_starts_in_a_user_scope_a_stopping_lander_unit_leaves_running(
    monkeypatch,
):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    started = []
    tools.spawn_host_tests(
        "7", HEAD, PRIMARY, popen=lambda argv, **kw: started.append((argv, kw))
    )
    [(argv, kw)] = started
    assert argv[:3] == ["systemd-run", "--user", "--scope"]
    assert argv[-4:] == ["deploy_tools.land_lib.host_tests", "7", HEAD, str(PRIMARY)]
    assert kw["env"]["XDG_RUNTIME_DIR"] == f"/run/user/{os.getuid()}"


def test_a_landing_goes_on_while_its_host_run_waits_for_a_test_slot(
    tmp_path, monkeypatch
):
    """The landing starts the run and never waits on it, so no slot wait reaches its limits."""
    stubs = fake_bin(tmp_path, **{"systemd-run": "#!/bin/sh\nexec sleep 30\n"})
    monkeypatch.setenv("PATH", path_with(stubs))
    started = []

    def popen(argv, **kw):
        started.append(subprocess.Popen(argv, **kw))

    tools.spawn_host_tests("7", HEAD, PRIMARY, popen=popen)
    [queued] = started
    try:
        assert queued.poll() is None
    finally:
        queued.kill()
        queued.wait(timeout=30)


def test_a_host_run_past_its_limit_leaves_no_pytest_waiting_for_a_slot(
    tmp_path, monkeypatch
):
    waiting = tmp_path / "waiting"
    stubs = fake_bin(
        tmp_path / "bin", uv=f"#!/bin/sh\nsleep 20 &\necho $! > {waiting}\nwait\n"
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    with pytest.raises(subprocess.TimeoutExpired):
        host_tests.run_pytest(tmp_path, ["test_x.py"], timeout_s=1)
    pid = waiting.read_text().strip()

    def alive() -> bool:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except FileNotFoundError, ProcessLookupError:
            return False
        return stat.rpartition(")")[2].split()[0] != "Z"

    deadline = time.monotonic() + 10
    while alive():
        assert time.monotonic() < deadline, "the queued run outlived the time limit"
        time.sleep(0.05)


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


def test_the_selection_reads_the_table_it_fetches_into_the_checkout(tmp_path):
    checkout = init_repo(tmp_path / "repo")
    module = "tests/test_reads_x.py"
    commit(checkout, "base", **{module: "", "tests/test_other.py": "", "x.py": "1\n"})
    commit(checkout, "change", **{"x.py": "2\n"})

    def fetch(into: Path) -> str:
        blobs = affected_table.tracked_blobs(into)
        rows = affected_table.Table()
        for name, read in ((module, "x.py"), ("tests/test_other.py", module)):
            row = affected_table.Row(
                frozenset({read}), frozenset(), affected_table.Missing(), frozenset()
            )
            rows.put(name, row, blobs[name])
        affected_table.dump(rows, suite_tables.affected_path(into))
        return "fetched"

    assert host_tests.select(checkout, fetch).modules == [module]


def test_a_selection_of_the_whole_census_is_skipped_unrun(tmp_path):
    def never(checkout, modules):
        raise AssertionError("ran pytest")

    result = _merge(tmp_path, Selection(["tests/test_a.py"], True, "no rows"), never)
    assert result.verdict is Verdict.SKIPPED


def test_a_head_that_does_not_merge_onto_master_reads_error(tmp_path):
    result = _merge(tmp_path, Selection([], False, ""), _pytest(0, ""), "merge")
    assert result.verdict is Verdict.ERROR
    assert "git merge failed: merge broke" in result.why


@pytest.fixture(autouse=True)
def _checkouts_under_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))


def _run(tmp_path, ci_passed=lambda head: False, head=HEAD):
    host_tests.run(
        "7",
        head,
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


def test_a_run_logs_its_verdict_then_the_hosted_one_for_the_same_head(
    tmp_path, verdict_record
):
    _run(tmp_path)
    host, hosted = _logged(verdict_record)
    assert (host["pr"], host["head"], host["host"], host["failed"]) == (
        "7",
        HEAD,
        "red",
        ["t::x"],
    )
    assert (hosted["pr"], hosted["head"], hosted["hosted"]) == ("7", HEAD, "red")


def test_a_run_killed_while_it_polls_ci_has_already_logged_its_verdict(
    tmp_path, verdict_record
):
    def killed(head):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(tmp_path, ci_passed=killed)
    [host] = _logged(verdict_record)
    assert host["host"] == "red"


def test_a_run_that_finds_every_slot_held_logs_skipped(tmp_path, verdict_record):
    directory = host_tests.lock_dir()
    held = [flock.lock_file(str(directory / n)) for n in host_tests.SLOT_NAMES]
    assert None not in held
    try:
        _run(tmp_path)
    finally:
        for fd in filter(None, held):
            os.close(fd)
    [entry] = _logged(verdict_record)
    assert entry["host"] == "skipped"


def _holding_a_run_of(head: str) -> int:
    fd = flock.lock_file(
        str(host_tests.lock_dir() / host_tests.run_lock_name("7", head))
    )
    assert fd is not None
    return fd


def test_a_second_run_of_the_same_head_logs_nothing(tmp_path, verdict_record):
    fd = _holding_a_run_of(HEAD)
    try:
        _run(tmp_path)
    finally:
        os.close(fd)
    assert _logged(verdict_record) == []


def test_a_new_head_runs_while_the_old_head_still_polls_ci(tmp_path, verdict_record):
    fd = _holding_a_run_of(HEAD)
    try:
        _run(tmp_path, head="b" * 40)
    finally:
        os.close(fd)
    assert {entry["head"] for entry in _logged(verdict_record)} == {"b" * 40}


def test_a_head_with_no_hosted_verdict_by_the_deadline_logs_none():
    reads = []
    assert host_tests.await_hosted(HEAD, reads.append, sleep=lambda s: None) is None
    assert len(reads) == host_tests.HOSTED_WAIT_S // host_tests.HOSTED_POLL_S
