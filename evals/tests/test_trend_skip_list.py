"""`trend.skip_list` and `trend.py --skip-list`: the cases the weekly sweep may leave out.

Run: uv run pytest evals/tests/test_trend_skip_list.py
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_trend import _report_case
from trend import (
    FULL_RUN_EVERY_S,
    NO_SIGNAL_RC,
    RUNS_KEY,
    load_history,
    main,
    record_run,
    skip_list,
    write_json,
)


def _skipped_case(cid):
    return {
        "id": cid,
        "status": "SKIPPED",
        "thresholdMet": None,
        "healthy": 0,
        "passes": 0,
        "passRate": 0,
        "costUsd": 0,
        "k": 0,
        "allPass": False,
        "_runs": [],
    }


def _weekly(runs, start=0):
    """History from (epoch, {case id: PASS | FAIL | SKIPPED}) sweeps, one week apart from `start`."""
    hist = {}
    for week, (epoch, cases) in enumerate(runs):
        report = [
            _skipped_case(cid)
            if status == "SKIPPED"
            else _report_case(cid, status, status == "PASS", costUsd=0.1)
            for cid, status in cases.items()
        ]
        record_run(
            hist, report, ts=start + week * 7 * 86400, mode="hermetic", epoch=epoch
        )
    return hist


def _skips(hist, epoch="e1", case_ids=("a/1", "a/2")):
    now = hist[RUNS_KEY][-1]["ts"] + 7 * 86400
    return skip_list(hist, epoch=epoch, now=now, case_ids=set(case_ids))


THREE_PASSES = [("e1", {"a/1": "PASS", "a/2": "FAIL"})] * 3


def test_skip_list_names_a_case_stable_within_the_epoch():
    assert _skips(_weekly(THREE_PASSES)) == ["a/1"]


def test_skip_list_keeps_a_skipped_case_on_the_list():
    hist = _weekly([*THREE_PASSES, ("e1", {"a/1": "SKIPPED", "a/2": "PASS"})])
    assert _skips(hist) == ["a/1"]


def test_skip_list_is_empty_when_the_epoch_changed():
    assert _skips(_weekly(THREE_PASSES), epoch="e2") == []


def test_skip_list_is_empty_for_an_unknown_epoch():
    assert _skips(_weekly([("unknown", {"a/1": "PASS"})] * 3), epoch="unknown") == []


def test_skip_list_does_not_count_a_streak_that_spans_two_epochs():
    hist = _weekly([("e1", {"a/1": "PASS"})] * 2 + [("e2", {"a/1": "PASS"})] * 2)
    assert _skips(hist, epoch="e2") == []


def test_skip_list_is_empty_once_the_last_full_run_is_four_weeks_old():
    skipped = ("e1", {"a/1": "SKIPPED", "a/2": "PASS"})
    hist = _weekly([*THREE_PASSES, skipped, skipped, skipped])
    full_ts = hist[RUNS_KEY][2]["ts"]
    assert skip_list(
        hist, epoch="e1", now=full_ts + FULL_RUN_EVERY_S - 1, case_ids={"a/1"}
    ) == ["a/1"]
    assert (
        skip_list(hist, epoch="e1", now=full_ts + FULL_RUN_EVERY_S, case_ids={"a/1"})
        == []
    )


def test_skip_list_leaves_out_a_case_the_latest_run_did_not_record():
    hist = _weekly([*THREE_PASSES, ("e1", {"a/2": "PASS"})])
    assert _skips(hist) == []


def test_skip_list_leaves_out_a_case_with_no_case_file():
    assert _skips(_weekly(THREE_PASSES), case_ids=("a/2",)) == []


def test_main_records_a_run_where_every_case_was_skipped(tmp_path):
    hist = tmp_path / "history.json"
    report = tmp_path / "report.json"
    report.write_text(json.dumps([_skipped_case("a/1"), _skipped_case("a/2")]))
    assert main(["--history", str(hist), str(report)]) == 0
    saved = load_history(hist)
    assert saved[RUNS_KEY] == [
        {
            "ts": saved[RUNS_KEY][0]["ts"],
            "mode": "hermetic",
            "epoch": "unknown",
            "costUsd": 0.0,
            "skipped": 2,
        }
    ]
    assert saved["a/1"][-1]["status"] == "SKIPPED"


@pytest.mark.parametrize(
    "report",
    [
        pytest.param([], id="empty"),
        pytest.param(
            [
                _skipped_case("a/1"),
                _report_case("a/2", "INCONCLUSIVE", None, passes=0, healthy=0),
            ],
            id="skips-beside-a-dead-case",
        ),
    ],
)
def test_main_still_refuses_a_run_that_ran_nothing_healthy(tmp_path, report):
    hist = tmp_path / "history.json"
    (tmp_path / "report.json").write_text(json.dumps(report))
    assert main(["--history", str(hist), str(tmp_path / "report.json")]) == NO_SIGNAL_RC
    assert not hist.exists()


def test_main_skip_list_prints_one_id_per_line_from_the_case_files(tmp_path, capsys):
    hist = tmp_path / "history.json"
    write_json(hist, _weekly(THREE_PASSES))
    cases = tmp_path / "cases"
    (cases / "a").mkdir(parents=True)
    for cid in ("a/1", "a/2"):
        (cases / "a" / f"{cid[-1]}.json").write_text(json.dumps({"id": cid}))
    argv = [
        "--skip-list",
        "--history",
        str(hist),
        "--cases",
        str(cases),
        "--epoch",
        "e1",
    ]
    assert main(argv, now=21 * 86400) == 0
    assert capsys.readouterr().out == "a/1\n"


@pytest.mark.parametrize("argv", [[], ["--skip-list", "report.json"]])
def test_main_takes_either_a_report_or_skip_list(argv):
    with pytest.raises(SystemExit):
        main(argv)
