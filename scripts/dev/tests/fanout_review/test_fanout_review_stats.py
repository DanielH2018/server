"""The measures summed over the review records under one or more state directories.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_stats.py
"""

import json
from dataclasses import asdict

from dev.fanout_lib.review.review_record import Record
from dev.fanout_lib.review_stats import by_rung, load, summarize
from dev.fanout_lib.sizing import Rung


def _test_finding(subkind, confidence=0.8):
    return {"category": "test", "subkind": subkind, "confidence": confidence}


def _write(directory, name, record):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(record))


def _records(tmp_path):
    design = {"category": "design", "severity": "medium", "confidence": 0.8}
    landed = Record(
        "1",
        outcome="pr",
        costs={"implement": 1.0, "review": 2.0},
        findings=[_test_finding("vacuous"), _test_finding("scaffold", 0.3), design],
        actionable=[design],
    )
    held = Record(
        "2",
        outcome="needs-input",
        costs={"implement": 2.0},
        base_tests=3,
        base_passing=["t.py::a"],
        findings=[_test_finding("missing-coverage"), {**design, "severity": "low"}],
    )
    _write(tmp_path / "claude", "1-20261010T130000Z.json", asdict(landed))
    _write(tmp_path / "operator", "2-20261010T140000Z.json", asdict(held))
    # Written before the --since cut, by a pipeline whose record had other keys.
    _write(
        tmp_path / "operator",
        "3-20260901T000000Z.json",
        {
            "batch": "3",
            "outcome": "pr",
            "costs": {"red": 1.0, "implement": 1.0},
            "red_gate": "passed",
            "red_hunks_missed": ["a.py:3"],
        },
    )
    (tmp_path / "operator" / "3-stop-hook").mkdir()


def test_the_measures_are_summed_across_directories(tmp_path):
    _records(tmp_path)
    dirs = [tmp_path / "claude", tmp_path / "operator"]
    measures = summarize(load(dirs))
    assert measures == {
        "batches": 3,
        "outcomes": {"needs-input": 1, "pr": 2},
        "mean_cost": 2.33,
        "median_cost": 2.0,
        "spend": 7.0,
        "fix_rounds": 0,
        "remaining": 0,
        "base": {"batches": 1, "new": 3, "passing": 1},
        "verdicts": {"not-run": 3},
        "test_findings": {"vacuous": 1, "missing-coverage": 1},
        "design_findings": {"raised": 2, "acted_on": 1},
    }
    assert summarize(load(dirs, "2026-10-01"))["batches"] == 2


def test_a_resumed_units_record_adds_its_cost_and_no_batch():
    first = asdict(Record("1", outcome="needs-input", costs={"implement": 3.0}))
    again = asdict(Record("1", outcome="pr", costs={"conflict": 1.0}, resumed=True))
    measures = summarize([first, again])
    assert measures["batches"] == 1
    assert measures["outcomes"] == {"needs-input": 1}
    assert measures["mean_cost"] == 4.0


def test_by_rung_counts_a_resumed_unit_under_its_batchs_first_rung():
    first = Record(
        "3",
        implementer=Rung("opus", "medium", 20),
        models={"implement": "claude-opus-5-5"},
        costs={"implement": 5.0},
    )
    resumed = Record(
        "3",
        implementer=Rung("sonnet", "medium", 20),
        resumed=True,
        costs={"conflict": 2.0},
        verdict="VERDICT: settled (PR #3, def, tags: )",
    )
    ((rung, measures),) = by_rung([asdict(first), asdict(resumed)]).items()
    assert rung == "opus-medium (claude-opus-5-5)"
    assert (measures["spend"], measures["verdicts"]) == (7.0, {"settled": 1})
