"""The measured shard-weight check.

`shard_weight_gate.durations_complaints` is what CI's `--check-durations` step runs against the
durations report its own test step produced. Every complaint annotates; none fails the run.

Its arms read that one report. `heavy_unweighted` asks whether a costly file is MISSING from the
table; `stale_overweight` and `heavy_underweighted` ask whether a recorded number is still
roughly what the file costs. They are exercised through `durations_complaints` with an explicit
weights dict rather than through the CLI. The CLI tests below replace the table it loads, since
a checkout holds one only after a fetch.

`test_the_parser_reads_a_report_pytest_just_wrote` drives a real pytest subprocess on purpose:
every other test here feeds the parser a frozen string, so a change to pytest's report format
would leave them all green over a parser that had stopped matching anything.

Run: uv run pytest scripts/dev/tests/ci/test_pytest_shard_durations.py
"""

import sys

from dev import pytest_shard
from dev import shard_weight_gate
from lib.proc_testing import run

REPORT = """============================== slowest durations ===============================
21.40s call     scripts/heavy/tests/test_new_module.py::test_the_long_one
4.10s setup    scripts/heavy/tests/test_new_module.py::test_the_long_one
0.90s call     scripts/heavy/tests/test_new_module.py::test_the_short_one
17.31s call     tests/k8s/workloads/test_secret_consumer_census.py::test_every_consumer
0.01s call     scripts/dev/tests/repo_tools/test_run_as_cron.py::test_a_shell_builtin_still_runs

(58 durations < 0.005s hidden.  Use -vv to show these durations.)
"""

NEW_MODULE = "scripts/heavy/tests/test_new_module.py"


def test_the_parser_reads_a_report_pytest_just_wrote(tmp_path):
    """Non-vacuity against the installed pytest, not against a string this file also wrote.

    A frozen sample proves the regex matches a format someone typed out; only a real run
    proves it matches the format pytest emits today.
    """
    module = tmp_path / "test_measured_sample.py"
    module.write_text("import time\n\n\ndef test_sleeps():\n    time.sleep(0.05)\n")
    proc = run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n0",
            "--durations=0",
            "-p",
            "no:cacheprovider",
            str(module),
        ],
        cwd=tmp_path,
        # A nested pytest session pays its own collection and plugin load.
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout[-2000:]
    totals = shard_weight_gate.parse_durations(proc.stdout)
    assert totals, f"parsed nothing out of pytest's own report:\n{proc.stdout[-2000:]}"
    # pytest writes nodeids relative to the rootdir it picked, which is tmp_path here.
    assert totals[module.name] >= 0.05


POLE = "tests/repo/test_pole.py"


def _run_cli(tmp_path, report: str, weights: dict[str, float] | None = None) -> int:
    """`--check-durations` over `report`, against a table that records `weights`."""
    log = tmp_path / "durations.log"
    log.write_text(report)
    recorded = {POLE: 30.0} if weights is None else weights
    return pytest_shard.main(["--check-durations", str(log)], weights=lambda: recorded)


def test_the_cli_annotates_a_heavy_unweighted_module_and_exits_zero(tmp_path, capsys):
    """The contract with `ci.yml`: a bad weight reaches the run as an annotation naming what
    repairs it, and never fails the leg."""
    assert _run_cli(tmp_path, REPORT) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("::warning::") and NEW_MODULE in printed
    assert "--refresh-runner" in printed


def test_the_cli_exits_zero_when_every_heavy_module_is_recorded(tmp_path, capsys):
    """A report whose only heavy module measures its recorded cost, which the split already
    packs at that weight."""
    assert _run_cli(tmp_path, f"30.00s call     {POLE}::test_the_pole\n") == 0
    assert "no unweighted or under-recorded module" in capsys.readouterr().out
