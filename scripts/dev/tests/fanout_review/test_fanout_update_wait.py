"""A batch starts no `claude` while the weekly update holds its lock.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_update_wait.py
"""

import os

import pytest
from _review_fakes import _pipeline, _report

from dev.fanout_lib import telemetry
from dev.fanout_lib.update_wait import POLL_S, UPDATE_LOCK, WAIT_S, wait_for_update
from lib.flock import lock_file


@pytest.fixture
def update_lock(tmp_path, monkeypatch):
    """The descriptor of the update's lock, held in a home of its own."""
    home = tmp_path / "home"
    lock = home / UPDATE_LOCK
    lock.parent.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    fd = lock_file(str(lock))
    assert fd is not None
    return fd


def test_a_plain_batch_starts_once_the_update_ends(update_lock):
    events = []

    def sleep(_):
        events.append("wait")
        os.close(update_lock)

    telemetry.main(
        ["1345", "claude", "-p"],
        lambda *_: events.append("start"),
        sleep=sleep,
        prove=lambda _: "",
    )
    assert events == ["wait", "start"]


def test_a_review_phase_starts_once_the_update_ends(update_lock, tmp_path):
    events = []

    def sleep(_):
        events.append("wait")
        os.close(update_lock)

    pipeline, run = _pipeline(
        tmp_path, [_report("needs input: CI is red")], sleep=sleep
    )

    def recording(argv, stdin):
        if "claude" in argv:
            events.append("start")
        return run(argv, stdin)

    pipeline.run = recording
    pipeline.run_all()
    assert events[:2] == ["wait", "start"]


def test_a_lock_that_is_never_released_does_not_stop_a_batch(update_lock, capsys):
    slept = []
    wait_for_update(slept.append)
    assert sum(slept) == WAIT_S == len(slept) * POLL_S
    assert "starting anyway" in capsys.readouterr().err
    os.close(update_lock)


def test_a_host_that_never_updated_starts_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    slept = []
    wait_for_update(slept.append)
    assert slept == []
