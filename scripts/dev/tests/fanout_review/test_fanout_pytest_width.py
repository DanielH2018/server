"""Every review-pipeline phase runs pytest under its host's worker ceiling, not the user's 4.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_pytest_width.py
"""

import json
import os

import pytest
from _review_fakes import PR, _finding, _pipeline, _report
from dev.fanout_lib.review.held_hooks import PYTEST_WORKERS_ENV, pytest_workers


@pytest.mark.parametrize(
    ("cores", "workers"), [(4, 2), (8, 2), (12, 3), (16, 4), (32, 4), (None, 4)]
)
def test_the_ceiling_is_a_quarter_of_the_cores_between_two_and_four(cores, workers):
    assert pytest_workers(cores) == workers


def _env(argv: list[str]) -> dict:
    return json.loads(argv[argv.index("--settings") + 1]).get("env", {})


def test_every_phase_of_a_server_batch_on_an_8_core_host_runs_two_workers(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(os, "process_cpu_count", lambda: 8)
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [_finding("off by one")]}),
        _report(f"Fixed it. {PR}"),
        _report(structured={"summary": "resolved", "findings": []}),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    pipeline.run_all()
    phases = [phase for _, _, phase in run.claude]
    assert phases[:2] == ["implement", "review"] and len(phases) == 4
    for argv, _, phase in run.claude:
        # `_claude` adds the OTEL labels to this env too; the worker pin is the subject.
        assert _env(argv)[PYTEST_WORKERS_ENV] == "2", phase
