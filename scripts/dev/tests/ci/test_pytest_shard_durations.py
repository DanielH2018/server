"""CI's `--check-durations` step: the report parser, and the annotation that never fails a run.

Run: uv run pytest scripts/dev/tests/ci/test_pytest_shard_durations.py
"""

import sys

from dev import pytest_shard
from dev import shard_weight_gate
from lib.proc_testing import run


def test_the_parser_reads_a_report_pytest_just_wrote(tmp_path):
    """A frozen sample would stay green over a change to pytest's report format."""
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


NEW_MODULE = "scripts/heavy/tests/test_new_module.py"
POLE = "tests/repo/test_pole.py"


def _run_cli(tmp_path, report: str) -> int:
    """`--check-durations` over `report`, against a table that records `POLE` alone."""
    log = tmp_path / "durations.log"
    log.write_text(report)
    argv = ["--check-durations", str(log)]
    return pytest_shard.main(argv, weights=lambda: {POLE: 30.0})


def test_the_cli_annotates_a_heavy_unweighted_module_and_exits_zero(tmp_path, capsys):
    """The contract with `ci.yml`: a bad weight reaches the run as an annotation naming what
    repairs it, and never fails the leg."""
    assert _run_cli(tmp_path, f"21.40s call     {NEW_MODULE}::test_long\n") == 0
    printed = capsys.readouterr().out
    assert printed.startswith("::warning::") and NEW_MODULE in printed
    assert "--refresh-runner" in printed


def test_the_cli_exits_zero_when_every_heavy_module_is_recorded(tmp_path, capsys):
    """A report whose only heavy module measures its recorded cost, which the split already
    packs at that weight."""
    assert _run_cli(tmp_path, f"30.00s call     {POLE}::test_the_pole\n") == 0
    assert "no unweighted or under-recorded module" in capsys.readouterr().out
