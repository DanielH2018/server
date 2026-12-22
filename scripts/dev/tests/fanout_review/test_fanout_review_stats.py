"""The measures summed over the review records under one or more state directories.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_stats.py
"""

import json
from dataclasses import asdict

from dev.fanout_lib.review.review_record import Record, actionable
from dev.fanout_lib.review_stats import by_rung, load, main, render, summarize
from dev.fanout_lib.sizing import Rung


def _test_finding(subkind, confidence=0.8):
    return {"category": "test", "subkind": subkind, "confidence": confidence}


def _write(directory, name, record):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(json.dumps(record))


def _records(tmp_path):
    landed = Record(
        "1",
        outcome="pr",
        costs={"implement": 1.0, "review": 2.0},
        findings=[_test_finding("vacuous"), _test_finding("scaffold", 0.3)],
    )
    held = Record(
        "2",
        outcome="needs-input",
        costs={"implement": 2.0},
        base_tests=3,
        base_passing=["t.py::a"],
        findings=[_test_finding("missing-coverage")],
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
    measures = summarize(load([tmp_path / "claude", tmp_path / "operator"]))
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
        "design_findings": {"raised": 0, "acted_on": 0},
    }


def test_since_drops_older_records_and_json_prints_the_measures(tmp_path, capsys):
    _records(tmp_path)
    dirs = ["--dir", str(tmp_path / "claude"), "--dir", str(tmp_path / "operator")]
    assert main([*dirs, "--since", "2026-10-01", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["batches"] == 2
    assert main(dirs) == 0
    assert capsys.readouterr().out == (
        "3 batches, mean cost $2.33\n"
        "  outcomes: needs-input 1, pr 2\n"
        "  new tests passing without the fix: 1 of 3 in 1 batches\n"
        "  test findings at confidence 0.5+: missing-coverage 1, vacuous 1\n"
        "  design findings: 0 raised, 0 reached the fix round\n"
    )


def test_the_design_line_counts_every_design_finding_and_those_the_fix_round_took():
    acted = {"category": "design", "severity": "medium", "confidence": 0.8}
    graded_low = {"category": "design", "severity": "low", "confidence": 0.9}
    unsure = {"category": "design", "severity": "medium", "confidence": 0.2}
    other = {"category": "correctness", "severity": "high", "confidence": 0.9}
    found = [acted, graded_low, unsure, other]
    rows = [
        asdict(Record("1", findings=found, actionable=actionable(found))),
        asdict(Record("2", findings=[graded_low])),
    ]
    measures = summarize(rows)
    assert measures["design_findings"] == {"raised": 4, "acted_on": 1}
    assert "  design findings: 4 raised, 1 reached the fix round (25%)" in (
        render(measures).splitlines()
    )


def test_no_record_prints_one_line(tmp_path, capsys):
    assert main(["--dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "no review records\n"


def test_a_resumed_units_record_adds_its_cost_and_no_batch():
    first = asdict(Record("1", outcome="needs-input", costs={"implement": 3.0}))
    again = asdict(Record("1", outcome="pr", costs={"conflict": 1.0}, resumed=True))
    measures = summarize([first, again])
    assert measures["batches"] == 1
    assert measures["outcomes"] == {"needs-input": 1}
    assert measures["mean_cost"] == 4.0


def _rung_records(tmp_path):
    sonnet = Rung("sonnet", "medium", 20)
    records = {
        "1-20261120T100000Z.json": Record(
            "1",
            implementer=sonnet,
            outcome="pr",
            costs={"implement": 1.0},
            fix_rounds=1,
            verdict="VERDICT: settled (PR #1, abc, tags: )",
        ),
        "2-20261120T110000Z.json": Record(
            "2",
            implementer=sonnet,
            outcome="needs-input",
            costs={"implement": 3.0},
            remaining=[{"severity": "high"}],
            base_tests=4,
            base_passing=["t.py::a"],
        ),
        "3-20261120T120000Z.json": Record(
            "3", outcome="pr", costs={"implement": 5.0}, verdict="none (exit 75)"
        ),
        # The resumed unit ran on another rung; its cost and landing still belong to batch 3's.
        "3-20261121T120000Z.json": Record(
            "3",
            implementer=sonnet,
            resumed=True,
            costs={"conflict": 2.0},
            verdict="VERDICT: nothing-to-deploy (PR #3, def, tags: )",
        ),
    }
    for name, record in records.items():
        _write(tmp_path, name, asdict(record))


def test_by_rung_counts_each_batch_under_its_first_records_rung(tmp_path, capsys):
    _rung_records(tmp_path)
    rungs = by_rung(load([tmp_path]))
    assert list(rungs) == ["opus-medium", "sonnet-medium"]
    opus, sonnet = rungs["opus-medium"], rungs["sonnet-medium"]
    assert (opus["batches"], opus["spend"], opus["median_cost"]) == (1, 7.0, 7.0)
    assert opus["verdicts"] == {"nothing-to-deploy": 1}
    assert (sonnet["batches"], sonnet["spend"], sonnet["median_cost"]) == (2, 4.0, 2.0)
    assert sonnet["outcomes"] == {"needs-input": 1, "pr": 1}
    assert (sonnet["fix_rounds"], sonnet["remaining"]) == (1, 1)
    assert sonnet["verdicts"] == {"not-run": 1, "settled": 1}
    assert main(["--dir", str(tmp_path), "--by-rung"]) == 0
    assert capsys.readouterr().out == (
        "3 batches in 2 rungs, spend $11.00\n"
        "  opus-medium    1 batches, $7.00 (median $7.00), fix rounds 0, remaining 0, "
        "passing on base 0/0; outcomes: pr 1; verdicts: nothing-to-deploy 1\n"
        "  sonnet-medium  2 batches, $4.00 (median $2.00), fix rounds 1, remaining 1, "
        "passing on base 1/4 (25%); outcomes: needs-input 1, pr 1; "
        "verdicts: not-run 1, settled 1\n"
    )


def test_by_rung_keeps_two_versions_of_one_rung_apart():
    records = [
        asdict(Record("1", models={"implement": "claude-opus-5-5"})),
        asdict(Record("2", models={"implement": "claude-opus-5-6"})),
        asdict(Record("3")),
    ]
    assert list(by_rung(records)) == [
        "opus-medium",
        "opus-medium (claude-opus-5-5)",
        "opus-medium (claude-opus-5-6)",
    ]


def test_a_landing_that_printed_no_verdict_line_reads_none():
    record = asdict(Record("1", outcome="pr", verdict="none (exit 1)"))
    assert summarize([record])["verdicts"] == {"none": 1}
