"""A failed run exits 1 and ends on its failure, and `--github-report` names each failed test to CI.

`phase_timing` is loaded beside the plugin so a second summary-printing plugin is in the run, and
`slot_gate` and `xdist_width` because each wraps `pytest_cmdline_main`: a wrapper that drops the
exit status makes every red run exit 0. `GITHUB_STEP_SUMMARY` points into the scratch tree, so
a CI run of these tests leaves the real job summary alone.

Run: uv run pytest tests/repo/suite/test_failure_report.py
"""

from pathlib import Path

from _helpers import REPO
from _nested_pytest import run_nested_pytest
from lib import run_slots, yaml_fast
from lib.json_types import as_object

_MODULE = """
import pytest


def test_passes():
    pass


def test_compares():
    assert 1 == 2, "one is not two, nor three"


def test_fails_too():
    raise RuntimeError("boom")


@pytest.fixture
def broken():
    raise RuntimeError("no fixture")


def test_errors_in_setup(broken):
    pass
"""


def _run(tmp_path: Path, *args: str) -> tuple[str, Path]:
    (tmp_path / "test_scratch.py").write_text(_MODULE)
    summary = tmp_path / "summary.md"
    summary.write_text("### written by a test\n")
    slots = tmp_path / "slots"
    slots.mkdir()
    plugins = ("slot_gate", "xdist_width", "phase_timing", "failure_report")
    done = run_nested_pytest(
        tmp_path,
        *("-n", "2", "--durations=0"),
        *(flag for plugin in plugins for flag in ("-p", plugin)),
        *args,
        **{"GITHUB_STEP_SUMMARY": str(summary), run_slots.DIR_ENV: str(slots)},
    )
    assert done.returncode == 1, done.stdout + done.stderr
    return done.stdout, summary


def test_failures_print_after_the_durations_and_before_the_short_summary(tmp_path):
    out, _ = _run(tmp_path)
    failures = out.index("= FAILURES =")
    assert out.index("slowest durations") < failures, out
    assert out.index("phase timing") < failures, out
    assert failures < out.index("short test summary info"), out
    assert out.count("= FAILURES =") == 1, out


def test_github_report_annotates_each_failed_test_at_its_crash_line(tmp_path):
    out, _ = _run(tmp_path, "--github-report")
    annotations = [line for line in out.splitlines() if line.startswith("::error")]
    assert sorted(annotations) == sorted(
        [
            "::error file=test_scratch.py,line=10,title=test_scratch.py%3A%3Atest_compares"
            "::AssertionError: one is not two, nor three",
            "::error file=test_scratch.py,line=14,title=test_scratch.py%3A%3Atest_fails_too"
            "::RuntimeError: boom",
            "::error file=test_scratch.py,line=19,title=test_scratch.py%3A%3Atest_errors_in_setup"
            "::RuntimeError: no fixture",
        ]
    ), out


def test_github_report_leads_the_job_summary_with_a_count_line(tmp_path):
    _, summary = _run(tmp_path, "--github-report")
    lines = summary.read_text().splitlines()
    assert lines[0] == "**pytest: 2 failed, 1 error, 1 passed**", lines
    assert (
        "- `test_scratch.py::test_compares`: AssertionError: one is not two, nor three"
        in lines
    )
    assert (
        "- `test_scratch.py::test_errors_in_setup`: RuntimeError: no fixture" in lines
    )
    assert lines[-1] == "### written by a test", lines


def test_ci_runs_the_suite_with_github_report_and_no_colour():
    workflow: dict = as_object(
        yaml_fast.safe_load((REPO / ".github/workflows/ci.yml").read_text()), "ci.yml"
    )
    [run] = [
        step["run"]
        for step in workflow["jobs"]["pytest"]["steps"]
        if step.get("name") == "Run the test suite"
    ]
    assert "--github-report" in run, run
    assert "--color" not in run, run
