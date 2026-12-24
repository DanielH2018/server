"""The weekly Claude Code update leaves a working launcher and a verdict, whatever happens.

The shipped script runs under bash with the real check library. A stub `claude` stands in for
each installed version, laid out as the native installer does: a link in `~/.local/bin` to a file
per version.

Run: uv run pytest hosts/tests/host_checks/test_claude_update.py
"""

import os
import re

import pytest
from _helpers import REPO
from _host_packages import package, shipped_text
from lib.proc_testing import fake_bin, run, write_exec

SCRIPT = REPO / "hosts" / "components" / "claude-code" / "files" / "claude-update.sh"
CHECK_LIB_DIR = REPO / "hosts" / "components" / "check-lib" / "files"
UNITS = "/usr/lib/systemd/system"

MOVE = 'ln -sfn "$HOME/.local/share/claude/versions/2.0.0" "$HOME/.local/bin/claude"\n'
SAY_UPDATED = "echo Successfully updated from 1.0.0 to version 2.0.0\n"
# What `claude update` does in each failure, after which 1.0.0 must still be the version.
FAILURES = {
    "exits non-zero": "echo network down\nexit 1\n",
    "moved the launcher, then failed": MOVE + "exit 1\n",
    "says nothing was updated, and exits 0": "echo Another Claude process is updating\n",
    "installed a version that does not start": MOVE + SAY_UPDATED,
}


def _run(tmp_path, update: str, *, new: str = "echo 2.0.0\n", textfile: bool = True):
    """Run the script with `update` as 1.0.0's update command and `new` as version 2.0.0.

    Returns the finished process, the check file's series and the version the launcher starts.
    """
    home = tmp_path / "home"
    versions = home / ".local" / "share" / "claude" / "versions"
    launcher = home / ".local" / "bin" / "claude"
    launcher.parent.mkdir(parents=True)
    versions.mkdir(parents=True)
    write_exec(
        versions / "1.0.0",
        f'#!/bin/bash\n[[ "$1" == --version ]] && {{ echo 1.0.0; exit 0; }}\n{update}',
    )
    write_exec(versions / "2.0.0", f"#!/bin/bash\n{new}")
    launcher.symlink_to(versions / "1.0.0")
    results = tmp_path / "textfile"
    if textfile:
        results.mkdir()
    done = run(
        ["bash", str(SCRIPT)],
        env={
            **os.environ,
            "HOME": str(home),
            "HOMELAB_LIB_DIR": str(CHECK_LIB_DIR),
            "TEXTFILE_DIR": str(results),
        },
        # The limits are real time, so a stub enforces a short one with the real `timeout`.
        stub_bin=fake_bin(
            tmp_path / "bin", timeout='shift 3\nexec /usr/bin/timeout 2 "$@"\n'
        ),
    )
    prom = results / "claude-update.prom"
    lines = prom.read_text().splitlines() if prom.exists() else []
    series = dict(line.rsplit(" ", 1) for line in lines if not line.startswith("#"))
    return done, series, launcher.resolve().name


SUCCESS = 'homelab_check_success{check="claude-update"}'


def test_an_update_reports_both_versions(tmp_path):
    done, series, version = _run(tmp_path, MOVE + SAY_UPDATED)
    assert (done.returncode, series[SUCCESS], version) == (0, "1", "2.0.0")
    assert "status=up was 1.0.0, is 2.0.0" in done.stderr


def test_a_version_that_is_already_the_newest_reads_up(tmp_path):
    _, series, version = _run(
        tmp_path, 'echo "Claude Code is up to date (1.0.0)"\nexit 0\n'
    )
    assert (series[SUCCESS], version) == ("1", "1.0.0")


@pytest.mark.parametrize("update", FAILURES.values(), ids=FAILURES)
def test_a_failed_update_keeps_the_version_it_found(tmp_path, update):
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-update`, the weekly update of the operator's Claude Code)
    done, series, version = _run(tmp_path, update, new="exit 126\n")
    assert (done.returncode, series[SUCCESS], version) == (0, "0", "1.0.0")
    assert "status=down" in done.stderr


def test_an_update_that_hangs_is_cut_off_with_a_verdict(tmp_path):
    done, series, version = _run(tmp_path, MOVE + "sleep 60\n")
    assert (done.returncode, series[SUCCESS], version) == (0, "0", "1.0.0")
    assert "exit 124" in done.stderr


def test_a_new_version_that_hangs_at_start_is_taken_back(tmp_path):
    _, series, version = _run(tmp_path, MOVE + SAY_UPDATED, new="sleep 60\n")
    assert (series[SUCCESS], version) == ("0", "1.0.0")


def test_a_verdict_that_cannot_be_written_fails_the_run(tmp_path):
    done, _, _ = _run(tmp_path, MOVE + SAY_UPDATED, textfile=False)
    assert done.returncode == 1


def test_the_script_gives_up_inside_the_units_five_minutes():
    text = SCRIPT.read_text()
    limits = dict(re.findall(r"^(\w+)=(\d+)$", text, re.M))
    calls = re.findall(r'timeout -k (\d+) "\$(\w+)" "\$LAUNCHER"', text)
    assert len(calls) == text.count('"$LAUNCHER" --version') + 1 == 3
    unit = shipped_text("daniel-box", f"{UNITS}/homelab-claude-update.service")
    assert "\nTimeoutStartSec=5min\n" in unit
    assert sum(int(kill) + int(limits[name]) for kill, name in calls) < 300


def test_only_daniel_box_ships_the_update():
    timer = f"{UNITS}/homelab-claude-update.timer"
    assert timer in package("daniel-box").files
    assert timer not in package("daniel-server").files


def test_the_update_covers_the_copy_the_phone_host_runs():
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-update`, the weekly update of the operator's Claude Code)
    update, phone = (
        re.findall(r"^User=(.+)$", shipped_text("daniel-box", f"{UNITS}/{unit}"), re.M)
        for unit in ("homelab-claude-update.service", "homelab-claude-rc.service")
    )
    assert update == phone != []
