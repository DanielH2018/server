"""The landing turn's lock, handing it over, and the PR lock.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_turn_lock.py
"""

import json
import os
import pwd
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from _land_fakes import Fakes
from deploy_tools import land
from deploy_tools.land_lib import detach, fresh, lock_files, pr_lock, turn
from lib.proc_testing import fake_bin, path_with

HEAD = "a" * 40


def test_the_lock_admits_one_holder_until_it_gives_the_turn_up(tmp_path):
    lock = tmp_path / "turn.lock"
    give_up = turn.try_take(lock)
    assert give_up is not None
    assert turn.try_take(lock) is None
    give_up()
    again = turn.try_take(lock)
    assert again is not None
    again()


def test_the_lock_file_is_readable_by_every_user_whatever_the_umask(tmp_path):
    lock = tmp_path / "turn.lock"
    old = os.umask(0o077)
    try:
        give_up = turn.try_take(lock)
    finally:
        os.umask(old)
    assert give_up is not None
    give_up()
    assert lock.stat().st_mode & 0o777 == 0o644


def test_a_turn_given_up_is_free_while_a_handed_copy_of_it_stays_open(tmp_path):
    lock = tmp_path / "turn.lock"
    held = turn.try_take(lock)
    assert held is not None
    copy = os.dup(held.fd)
    held()
    again = turn.try_take(lock)
    assert again is not None
    again()
    os.close(copy)


def test_a_landing_that_hands_its_turn_over_leaves_it_locked(tmp_path, landing):
    lock = tmp_path / "turn.lock"
    ln, _ = landing(Fakes())
    ln.tools = replace(ln.tools, try_turn=lambda: turn.try_take(lock))

    def hand_over_in_turn() -> None:
        with turn.held(ln) as take_turn:
            assert take_turn("")[0]
            ln.hand_over_turn("its code lags master")

    with pytest.raises(turn.HandOver) as raised:
        hand_over_in_turn()
    assert turn.try_take(lock) is None
    os.close(raised.value.fd)
    assert turn.try_take(lock) is not None


def test_a_landing_handed_the_turn_holds_it_at_once_until_it_ends(
    tmp_path, landing, monkeypatch
):
    lock = tmp_path / "turn.lock"
    handed = turn.try_take(lock)
    assert handed is not None
    monkeypatch.setenv(fresh.TURN_FD_ENV, str(os.dup(handed.fd)))
    os.close(handed.fd)
    ln, calls = landing(Fakes())
    with turn.held(ln) as take_turn:
        assert take_turn("") == (True, 0)
        assert turn.try_take(lock) is None
    assert [c for c in calls if c[0] == "try_turn"] == []
    assert fresh.TURN_FD_ENV not in os.environ
    assert turn.try_take(lock) is not None


def test_a_landing_handed_the_turn_never_hands_it_on(tmp_path, landing, monkeypatch):
    handed = turn.try_take(tmp_path / "turn.lock")
    assert handed is not None
    monkeypatch.setenv(fresh.TURN_FD_ENV, str(handed.fd))
    ln, _ = landing(Fakes())
    with turn.held(ln) as take_turn:
        take_turn("")
        assert ln.hand_over_turn("master moved again") is None


def _live_landing(pr: str) -> pr_lock.Held:
    """The PR lock as another process's landing holds it: this process names no held PR."""
    held = pr_lock.take(pr, "daniel-box")
    assert isinstance(held, pr_lock.Held)
    del os.environ[pr_lock.HELD_ENV]
    return held


def test_a_second_landing_of_a_live_pr_is_refused_naming_the_first(land_run):
    first = _live_landing("999")
    try:
        rc, out, _, calls, logline = land_run(["--arm-merge", "--await-merge"])
    finally:
        first.release()
    result, verdict = out.rstrip().splitlines()[-2:]
    assert rc == 75
    assert result.startswith(
        "LAND-RESULT: verdict=refused cause=landing-live exit=75 pr=999 "
    )
    user = pwd.getpwuid(os.geteuid()).pw_name
    assert f"(host daniel-box, pid {os.getpid()}, user {user}, " in verdict
    # It read and merged nothing, and the live landing writes the PR's annotation.
    assert [c[0] for c in calls if c[0] in ("gh", "gh_json", "logger")] == []
    assert logline == ""


def test_a_landing_of_another_pr_is_not_refused(land_run):
    other = _live_landing("998")
    files = {"files": [{"path": "docs/deploy/landing/landing.md"}], "changedFiles": 1}
    try:
        rc, out, *_ = land_run(
            [],
            Fakes(
                gh_views={"files,changedFiles,headRefOid": files}, derived=([], "pr")
            ),
        )
    finally:
        other.release()
    assert rc == 0 and "VERDICT: nothing-to-deploy (PR #999" in out


def test_a_lock_left_by_a_dead_landing_refuses_nothing():
    scripts = Path(pr_lock.__file__).resolve().parents[2]
    dies_holding = (
        "import os\n"
        "from deploy_tools.land_lib import pr_lock\n"
        "assert isinstance(pr_lock.take('7', 'daniel-box'), pr_lock.Held)\n"
        "os._exit(0)\n"
    )
    dead = subprocess.Popen(
        [sys.executable, "-c", dies_holding],
        env={**os.environ, "PYTHONPATH": str(scripts)},
    )
    assert dead.wait(timeout=60) == 0
    left = Path(os.environ[lock_files.TURN_DIR_ENV]) / pr_lock.lock_name("7")
    assert json.loads(left.read_text())["pid"] == dead.pid

    held = pr_lock.take("7", "daniel-box")
    assert isinstance(held, pr_lock.Held)
    held.release()


# The threads are the xdist worker's; `land.sh --detach` forks single-threaded.
@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning"
)
def test_a_detached_landing_holds_its_pr_lock_and_records_its_log_until_it_ends(
    tmp_path, landing, monkeypatch, capsys
):
    monkeypatch.setenv(pr_lock.HELD_ENV, "")
    # Refused so the fork creates no real scope when this suite runs inside a fan-out unit.
    stubs = fake_bin(tmp_path / "bin", busctl="#!/bin/sh\nexit 1\n")
    monkeypatch.setenv("PATH", path_with(stubs))
    done = tmp_path / "done"
    lock = pr_lock.take("7", "daniel-box")
    assert isinstance(lock, pr_lock.Held)

    def until_done() -> int:
        deadline = time.monotonic() + 60
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return 0

    ln, _ = landing(Fakes())
    opts = replace(ln.opts, pr="7", log_dir=str(tmp_path / "logs"))
    tools = replace(ln.tools, fork=detach.fork)
    try:
        # The fork closes the descriptor of pytest's capture, which the landing would print to.
        with capsys.disabled():
            assert land._detached(opts, tools, until_done, lock) == 0
        holder = pr_lock.take("7", "daniel-box")
        assert isinstance(holder, pr_lock.Holder)
        assert holder.pid == str(detach.recorded_pid(Path(holder.log)))
    finally:
        done.touch()
    deadline = time.monotonic() + 30
    while not isinstance(free := pr_lock.take("7", "daniel-box"), pr_lock.Held):
        assert time.monotonic() < deadline, "the lock outlived its detached landing"
        time.sleep(0.05)
    free.release()


def test_a_pr_lock_that_cannot_be_opened_lets_the_landing_go_on_without_it(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv(lock_files.TURN_DIR_ENV, str(tmp_path / "missing"))
    assert pr_lock.take("7", "daniel-box") is None
    assert "going on without it" in capsys.readouterr().err
