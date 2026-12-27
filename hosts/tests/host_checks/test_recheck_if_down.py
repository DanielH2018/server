"""A check script's second reading: homelab-check-lib.sh's `recheck_if_down`.

One bad reading must report nothing, and a lasting fault must still report. Each case runs a small
check that sources the real library, reads its verdicts from a file one line per run, and logs
what it reports.

Run: uv run pytest hosts/tests/host_checks/test_recheck_if_down.py
"""

import os

from _helpers import REPO
from lib.proc_testing import run, write_exec
from test_rkhunter_check import WARNINGS, _log, _run_check

LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"

CHECK = f"""#!/bin/bash
. {LIB} || exit 1
echo "$*" >>"$RUNS"
STATUS=$(sed -n "$(wc -l <"$RUNS")p" "$READINGS")
recheck_if_down "$STATUS"
echo "$STATUS" >>"$REPORTS"
[ "$STATUS" = up ]
"""


def _check(tmp_path, readings: list[str], recheck: str = ""):
    """Run the check with the argument `kit one`; returns (exit code, runs, reports)."""
    script = write_exec(tmp_path / "check.sh", CHECK)
    files = {name: tmp_path / name.lower() for name in ("RUNS", "READINGS", "REPORTS")}
    for path in files.values():
        path.touch()
    files["READINGS"].write_text("\n".join(readings) + "\n")
    done = run(
        [str(script), "kit one"],
        env={
            **os.environ,
            **{name: str(path) for name, path in files.items()},
            "HOMELAB_RECHECK": recheck,
            "HOMELAB_RECHECK_S": "0",
        },
    )
    runs, reports = (files[n].read_text().splitlines() for n in ("RUNS", "REPORTS"))
    return done.returncode, runs, reports


def test_one_bad_reading_reports_only_the_good_one_after_it(tmp_path):
    assert _check(tmp_path, ["down", "up"]) == (0, ["kit one", "kit one"], ["up"])


def test_a_lasting_fault_is_reported_once_after_the_second_reading(tmp_path):
    assert _check(tmp_path, ["down", "down"]) == (1, ["kit one"] * 2, ["down"])


def test_a_good_reading_is_taken_once(tmp_path):
    assert _check(tmp_path, ["up", "down"]) == (0, ["kit one"], ["up"])


def test_a_unit_that_turns_the_second_reading_off_reports_the_first(tmp_path):
    assert _check(tmp_path, ["down", "up"], recheck="1") == (1, ["kit one"], ["down"])


def test_rkhunter_scans_again_after_a_scan_that_broke_and_not_after_a_finding(
    tmp_path, monkeypatch
):
    # rkhunter reports an account change once, so a second scan would read clean.
    monkeypatch.setenv("HOMELAB_RECHECK", "")
    rescanned = {}
    for name, log in (("broke", None), ("finding", _log(warnings=WARNINGS))):
        (tmp_path / name).mkdir()
        _, _, lines, _ = _run_check(tmp_path / name, "", 1, log)
        rescanned[name] = any("reading again" in line for line in lines)
    assert rescanned == {"broke": True, "finding": False}
