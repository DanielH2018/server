"""What the delta review's findings count as once the fix head's file is checked.

A finding the delta reviewer repeats counts as left only if it quotes a line the file has at
the fix head; the rest are carried unverified. `FakeRunner.tree` is that head.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_delta.py
"""

import json

import pytest

from _review_fakes import PR, _finding, _pipeline, _report


def _record(tmp_path):
    (path,) = (tmp_path / "state").glob("1345-*.json")
    return json.loads(path.read_text())


def _fix_round(left):
    """Reports for a batch whose fix round leaves `left` behind, then lands."""
    first = _finding("off by one", confidence=0.9)
    return [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [first]}),
        _report(f"Fixed. {PR}"),
        _report(structured={"summary": "", "findings": left}),
        # A medium-or-worse leftover earns a second fix round; it commits nothing here.
        *[_report(f"Fixed again. {PR}") for f in left[:1] if f["severity"] != "low"],
        _report(f"Filed #9. {PR}"),
    ]


def test_a_leftover_the_fix_head_no_longer_holds_is_carried_unverified_not_left(
    tmp_path,
):
    """The delta review repeated a finding whose line the fix commit had rewritten."""
    stale = _finding("still off by one", severity="medium", confidence=0.8)
    stale["evidence"] = "the line the fix rewrote"
    pipeline, run = _pipeline(tmp_path, _fix_round([stale]))
    final = pipeline.run_all()
    assert not final["result"].startswith("needs input:")
    assert len(run.lands) == 2
    assert "0 left after the fix round" in run.comments[0]
    assert "1 more carried unverified" in run.comments[0]
    record = _record(tmp_path)
    assert record["remaining"] == []
    assert [f["title"] for f in record["unverified"]] == ["still off by one"]
    # Nothing is left, so nothing is filed.
    assert run.opened == []


def test_a_leftover_without_a_quote_or_a_file_at_the_fix_head_is_unverified(tmp_path):
    no_quote = _finding("no quote", severity="medium", confidence=0.8)
    del no_quote["evidence"]
    gone = _finding("gone", severity="medium", confidence=0.8)
    gone["file"] = "scripts/deleted.py"
    pipeline, _run = _pipeline(tmp_path, _fix_round([no_quote, gone]))
    pipeline.run_all()
    record = _record(tmp_path)
    assert record["remaining"] == []
    assert len(record["unverified"]) == 2


@pytest.mark.parametrize(
    "confidence", [0.7, 0.9], ids=["under-the-hold-bar", "over-the-hold-bar"]
)
def test_a_fix_whose_delta_review_failed_is_left_a_draft_for_a_person(
    tmp_path, confidence
):
    """Over the bar the unjudged finding holds the PR too, and that hold would start its CI."""
    found = _finding("off by one", severity="medium", confidence=confidence)
    reports = [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": [found]}),
        _report(f"Fixed. {PR}"),
        _report(is_error=True),
    ]
    pipeline, run = _pipeline(tmp_path, reports)
    run.draft = True
    # A run would register at once, so a pipeline that marked the draft ready would go on.
    run.ci_runs = [[1], [1, 2]]
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: the review did not complete (delta review: ")
    assert "review the diff at head bbb" in result
    assert run.lands == [] and run.readied == []


def test_a_leftover_whose_line_moved_a_few_lines_is_still_confirmed(tmp_path):
    moved = _finding("still off by one", severity="medium", confidence=0.8)
    moved["line"] = 3 + 7
    pipeline, run = _pipeline(tmp_path, _fix_round([moved]))
    final = pipeline.run_all()
    assert final["result"].startswith("needs input:")
    assert "1 left after the fix round" in run.comments[0]
    assert "carried unverified" not in run.comments[0]
    assert _record(tmp_path)["unverified"] == []
