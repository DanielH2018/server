"""A landing reads whether the ssh session that held each of its locks ended, before relying on it.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_lost_locks.py
"""

import os
import subprocess
import time
from dataclasses import replace

import pytest

from _land_fakes import Fakes
from _land_turn_fakes import (
    HEAD,
    MERGED,
    OPEN,
    START_VIEW,
    land_in_turn,
    recorded_holder,
)
from deploy_tools import land
from deploy_tools.land_lib import detach, fresh, pr_lock, slots, turn
from deploy_tools.land_lib.outcome import Cause, Outcome, Verdict
from lib.proc_testing import fake_bin

_SERIAL_PR = {
    "state,mergeable,headRefOid": [OPEN, OPEN, MERGED],
    START_VIEW: {"isDraft": False, **OPEN},
    "files,headRefOid": {
        "files": [{"path": "k8s/roles/longhorn/defaults/main.yml"}],
        "headRefOid": HEAD,
    },
}


@pytest.fixture
def ended():
    """An ssh session that has ended: nothing reads the pipe into its stdin any more."""
    with subprocess.Popen(["true"], stdin=subprocess.PIPE, text=True) as session:
        session.wait()
        yield session


@pytest.fixture
def silent_pr_lock(tmp_path, ssh_here, monkeypatch):
    """PR #999's lock, held over ssh by a landing that stopped writing its heartbeat.

    The turn host has freed it, so its session has ended. This process names no held PR,
    so it can take the lock again as another landing.
    """
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    monkeypatch.setenv(pr_lock.HELD_ENV, "")
    lock = pr_lock.take("999", "daniel-server", tmp_path, beat=0.1)
    assert isinstance(lock, pr_lock.Held)
    monkeypatch.delenv(pr_lock.HELD_ENV)
    lock.for_fork(tmp_path / "land.log")  # stops this process's heartbeat
    deadline = time.monotonic() + 30
    while not lock.lost():
        assert time.monotonic() < deadline, "the turn host never freed the silent lock"
        time.sleep(0.05)
    yield lock
    lock.release()


def _names(calls) -> list[str]:
    return ["merge" if c[0] == "gh" and "PUT" in c[1] else c[0] for c in calls]


def test_a_pr_lock_whose_ssh_session_ended_is_taken_again(tmp_path, silent_pr_lock):
    assert silent_pr_lock.take_back() is None
    assert not silent_pr_lock.lost()
    holder = recorded_holder("999", tmp_path)
    assert (holder.pid, holder.log) == (str(os.getpid()), str(tmp_path / "land.log"))


def test_a_landing_whose_pr_lock_another_landing_took_merges_nothing(
    tmp_path, silent_pr_lock, landing
):
    other = pr_lock.take("999", "daniel-box", tmp_path)
    assert isinstance(other, pr_lock.Held)
    ln, calls = landing(Fakes(gh_views=_SERIAL_PR))
    ln.direct_merge_subject = "Take turns"
    ln.pr_lock = silent_pr_lock
    try:
        with pytest.raises(Outcome) as stop:
            land_in_turn(ln)
    finally:
        other.release()
    assert (stop.value.rc, stop.value.verdict) == (75, Verdict.REFUSED)
    assert f"pid {os.getpid()}" in stop.value.error
    assert ln.ledger.cause == Cause.LANDING_LIVE
    assert "merge" not in _names(calls)


@pytest.fixture
def parent_pr_lock(tmp_path, ssh_here, monkeypatch):
    """PR #999's lock, held over ssh by a landing that moves to a fresh checkout."""
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    monkeypatch.setenv(pr_lock.HELD_ENV, "")
    lock = pr_lock.take("999", "daniel-server", tmp_path, beat=0.1)
    assert isinstance(lock, pr_lock.Held)
    yield lock
    lock.release()


def test_a_fresh_checkouts_landing_reads_its_parents_lost_pr_lock_before_the_merge(
    tmp_path, parent_pr_lock, landing, monkeypatch
):
    assert parent_pr_lock.session is not None
    monkeypatch.setenv(fresh.PR_LOCK_FD_ENV, str(os.dup(parent_pr_lock.session)))
    child = pr_lock.take("999", "daniel-server", tmp_path, beat=0.1)
    assert isinstance(child, pr_lock.Held)
    assert not child.lost()
    parent_pr_lock.for_fork(tmp_path / "land.log")  # stops the parent's heartbeat
    deadline = time.monotonic() + 30
    while not child.lost():
        assert time.monotonic() < deadline, "the child never read the lock lost"
        time.sleep(0.05)
    monkeypatch.delenv(pr_lock.HELD_ENV)
    other = pr_lock.take("999", "daniel-box", tmp_path)
    assert isinstance(other, pr_lock.Held)
    ln, calls = landing(Fakes(gh_views=_SERIAL_PR))
    ln.direct_merge_subject = "Take turns"
    ln.pr_lock = child
    try:
        with pytest.raises(Outcome) as stop:
            land_in_turn(ln)
    finally:
        other.release()
        child.release()
    assert (stop.value.rc, stop.value.verdict) == (75, Verdict.REFUSED)
    assert "merge" not in _names(calls)


def test_a_fresh_checkouts_landing_takes_back_its_lock_under_its_detached_parents_log(
    tmp_path, parent_pr_lock, monkeypatch
):
    log = tmp_path / "land.log"
    parent_pr_lock.for_fork(log)  # stops the parent's heartbeat
    assert parent_pr_lock.session is not None
    monkeypatch.setenv(fresh.PR_LOCK_FD_ENV, str(os.dup(parent_pr_lock.session)))
    monkeypatch.setenv(fresh.PR_LOCK_LOG_ENV, str(log))
    child = pr_lock.take("999", "daniel-server", tmp_path, beat=0.1)
    assert isinstance(child, pr_lock.Held)
    deadline = time.monotonic() + 30
    while not child.lost():
        assert time.monotonic() < deadline, "the child never read the lock lost"
        time.sleep(0.05)
    try:
        assert child.take_back() is None
        monkeypatch.delenv(pr_lock.HELD_ENV)
        later = pr_lock.take("999", "daniel-box", tmp_path)
    finally:
        child.release()
    assert isinstance(later, pr_lock.Holder)
    assert later.log == str(log)
    assert f"`cc-wait land 999 --log {log}`" in later.refusal("999", "daniel-box")


# The threads are the xdist worker's; `land.sh --detach` forks single-threaded. The ssh
# session passes to the fork, so this process never waits for it to end.
@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning",
    "ignore:subprocess .* is still running:ResourceWarning",
)
def test_a_detached_landing_reads_its_live_pr_lock_as_held(
    tmp_path, ssh_here, landing, monkeypatch, capsys
):
    """The ssh process is not the fork's child, so `Popen.poll` there reads it as ended."""
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    monkeypatch.setenv(pr_lock.HELD_ENV, "")
    # Refused so the fork creates no real scope when this suite runs inside a fan-out unit.
    fake_bin(tmp_path / "bin", busctl="#!/bin/sh\nexit 1\n")
    read = tmp_path / "lost"
    lock = pr_lock.take("7", "daniel-server", tmp_path, beat=0.2)
    assert isinstance(lock, pr_lock.Held)

    def reads() -> int:
        read.write_text(str(lock.lost()))
        return 0

    ln, _ = landing(Fakes())
    opts = replace(ln.opts, pr="7", log_dir=str(tmp_path / "logs"))
    # The fork closes the descriptor of pytest's capture, which the landing would print to.
    with capsys.disabled():
        assert (
            land._detached(opts, replace(ln.tools, fork=detach.fork), reads, lock) == 0
        )
    deadline = time.monotonic() + 30
    while not read.exists() or not read.read_text():
        assert time.monotonic() < deadline, "the detached landing never read its lock"
        time.sleep(0.05)
    assert read.read_text() == "False"


def test_a_serial_lock_whose_ssh_session_ended_is_taken_again_before_the_merge(
    landing, ended, capsys
):
    ln, calls = landing(Fakes(gh_views=_SERIAL_PR, serial=[ended, True]))
    ln.direct_merge_subject = "Take turns"
    land_in_turn(ln)
    serial = ("try_serial", "release_serial", "merge")
    assert [n for n in _names(calls) if n in serial] == [
        "try_serial",
        "release_serial",
        "try_serial",
        "merge",
    ]
    assert "the ssh session that held the serial lock ended" in capsys.readouterr().out


def test_a_slot_whose_ssh_session_ended_is_taken_again_before_the_next_step(
    landing, ended
):
    ln, calls = landing(Fakes(slot=[ended, True]))
    with slots.held(ln) as keep:
        keep()
        keep()
    assert [n for n in _names(calls) if n.endswith("_slot")] == [
        "try_slot",
        "release_slot",
        "try_slot",
        "release_slot",
    ]


def test_a_serial_lock_lost_after_the_merge_is_taken_again_before_the_next_step(
    landing, ended
):
    ln, calls = landing(Fakes(serial=[True]))
    ln.serial_lock = turn.SshLock(ended, lambda: calls.append(("release_serial",)))
    with slots.held(ln) as keep:
        keep()
    assert [n for n in _names(calls) if n.endswith("_serial")] == [
        "release_serial",
        "try_serial",
    ]
    assert ln.serial_lock is not None and not turn.lost(ln.serial_lock)


def test_a_serial_lock_another_landing_took_after_the_merge_warns_on_the_verdict(
    landing, ended
):
    ln, _ = landing(Fakes(serial=[False]))
    ln.serial_lock = turn.SshLock(ended, lambda: None)
    with slots.held(ln) as keep:
        keep()
    assert ln.serial_lock is None
    assert any("lost the serial lock after its merge" in w for w in ln.warnings)


def test_a_pipeline_reads_its_locks_before_each_step_past_the_merge(land_run, ended):
    rc, _, _, calls, _ = land_run([], Fakes(slot=[ended, True]))
    names = _names(calls)
    assert rc == 0
    assert names.index("release_slot") < names.index("await_ci")
    assert names.count("try_slot") == 2
