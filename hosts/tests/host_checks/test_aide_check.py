"""Guards on the weekly AIDE check's textfile verdict.

aide-check.sh keeps AIDE's exit code, logs it and writes it as a textfile verdict, and holds
three properties. A test says "pushes DOWN" for a run whose logged status is `down`:

AN ERROR EXIT PUSHES DOWN. Anything outside 0-7 means the check did not complete.

A DIFFERENCE NO PACKAGE EXPLAINS PUSHES DOWN. Package upgrades change files every week,
so a difference a package's digest accounts for, or one outside the paged trees, pushes UP with
its counts; the script's `DECIDED:` marker has the measurement.

THE BASELINE ADVANCES ONLY ON UP. A DOWN keeps aide.db until `--accept`, and a missing aide.db
is never created.

The two weekly scans, aide-check and rkhunter-check, share the write failure and timer tests.

Run: uv run pytest hosts/tests/host_checks/test_aide_check.py
"""

import re

import pytest
from _aide_check_run import (
    CHANGED_CONTENT,
    CLEAN_REPORT,
    DIFF_REPORT,
    ERROR_REPORT,
    _causes,
    _report,
    _run_check,
    _textfile,
)
from _host_packages import HOSTS, shipped_text
from test_rkhunter_check import _log, _run_check as _run_rkhunter

# Each weekly scan's timer, and the hosts that must ship it. daniel-pi0 runs no AIDE.
WEEKLY_TIMERS = {
    "homelab-aide-check.timer": ("daniel-box", "daniel-server"),
    "homelab-rkhunter-check.timer": HOSTS,
}


def test_a_clean_check_pushes_up(tmp_path):
    code, pushed, _, _ = _run_check(tmp_path, CLEAN_REPORT, rc=0)
    assert pushed[0] == "up", pushed
    assert "no differences" in pushed[1]
    assert code == 0


def test_entries_in_a_format_the_parser_cannot_read_push_down(tmp_path):
    """AIDE 0.19 widened the summary column by one, and every run since read as all explained."""
    narrower = CHANGED_CONTENT[:-1]
    report = _report(f"{narrower}: /etc/passwd", f"{CHANGED_CONTENT}: /home/ubuntu/x")
    _, pushed, _, _ = _run_check(tmp_path, report, rc=4)
    assert pushed[0] == "down", pushed
    assert pushed[1].startswith(
        "aide-check read 1 entries from a report that counts 0 added, 0 removed, 2 changed"
    ), pushed[1]


def test_an_error_exit_pushes_down_with_aides_error_line(tmp_path):
    """The check exits on its first line, so nothing was checked."""
    code, pushed, logged, _ = _run_check(tmp_path, ERROR_REPORT, rc=17)
    assert pushed[0] == "down", pushed
    assert "aide exited 17" in pushed[1]
    assert "ERROR: missing configuration" in pushed[1], pushed[1]
    assert code == 0
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "last week\n"
    # The durable record of the verdict, which Loki keeps.
    assert any(line.startswith("status=down ") for line in logged), logged


def test_a_held_lock_pushes_down_without_starting_a_second_scan(tmp_path):
    """A scan still running from last week holds the lock, so this week's run reports it."""
    code, pushed, logged, ran = _run_check(tmp_path, CLEAN_REPORT, rc=0, lock_held=True)
    assert not ran, "a second aide scan started beside the one holding the lock"
    assert pushed[0] == "down", pushed
    assert "previous aide-check run still holds" in pushed[1]
    assert any(line.startswith("status=down") for line in logged), logged
    assert code == 0


def test_a_completed_check_writes_success_1_with_its_deadline(tmp_path):
    """The textfile is the only verdict channel since the push left."""
    _run_check(tmp_path, DIFF_REPORT, rc=1)
    series = _textfile(tmp_path, "aide-check")
    assert series["homelab_check_success"] == "1"
    assert series["homelab_check_deadline_seconds"] == "626400"


def test_an_error_exit_and_a_held_lock_each_write_success_0(tmp_path):
    for name, held, cause in (
        ("error", False, "aide-error"),
        ("held", True, "still-running"),
    ):
        root = tmp_path / name
        root.mkdir()
        _run_check(root, ERROR_REPORT, rc=17, lock_held=held)
        assert _textfile(root, "aide-check")["homelab_check_success"] == "0", name
        assert _causes(root, "aide-check") == [cause], name


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(lambda root: _run_check(root, CLEAN_REPORT, rc=0), id="aide"),
        pytest.param(
            lambda root: _run_rkhunter(root, "", rc=0, log=_log()), id="rkhunter"
        ),
    ],
)
def test_a_verdict_it_cannot_write_exits_non_zero(tmp_path, scan):
    """A DOWN exits 0, so the unit's failed state is left to say that no verdict was written."""
    (tmp_path / "textfile").mkdir(mode=0o500)
    code, pushed, logged, _ = scan(tmp_path)
    assert pushed[0] == "up", pushed
    assert any("textfile write failed" in line for line in logged), logged
    assert code == 1


@pytest.mark.parametrize("timer", WEEKLY_TIMERS)
def test_the_timer_runs_a_slot_it_missed(timer):
    """daniel-pi0's timer was stopped over the 2026-11-09 03:00 slot and never ran it."""
    for host in WEEKLY_TIMERS[timer]:
        text = shipped_text(host, f"/usr/lib/systemd/system/{timer}")
        assert re.search(r"^Persistent=true$", text, re.M), host
