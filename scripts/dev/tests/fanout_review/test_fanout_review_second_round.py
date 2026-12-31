"""The second fix round a medium-or-worse leftover earns, and the cases that keep it to one.

12 of 13 `needs-input` batches with findings left after one fix round held a real defect, so a
finding of medium severity or worse that survives the first delta review gets one more fix and
delta review. Nothing else does.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_second_round.py
"""

from _review_fakes import (
    PR,
    _finding,
    _phases,
    _pipeline,
    _record,
    _report,
    fixed_review,
)

HEADS = ("aaa", "bbb", "ccc")


def _findings(*found):
    return _report(structured={"summary": "", "findings": list(found)})


def test_a_medium_leftover_gets_a_second_fix_and_delta_review_that_can_clear_it(
    tmp_path,
):
    # fact: docs/deploy/landing/deploy-page.md#Changes
    survivor = _finding("still off by one", severity="medium", confidence=0.7)
    reports = fixed_review(survivor) + [
        _report(f"Fixed again. {PR}"),
        _findings(),
    ]
    pipeline, run = _pipeline(tmp_path, reports, heads=HEADS)
    final = pipeline.run_all()
    assert _phases(run) == ["implement", "review", "fix", "review", "fix", "review"]
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    # The second fix is sent what the first one left, not the first review's finding.
    assert "still off by one" in run.claude[4][1]
    # The second delta review reads only the second fix, inside the whole change.
    assert "The fix round: `git diff bbb..ccc`" in run.claude[5][1]
    assert "git diff base0...ccc" in run.claude[5][1]
    record = _record(tmp_path)
    assert record["fix_rounds"] == 2
    assert record["remaining"] == []
    assert record["head"] == "ccc"
    assert "A second fix round ran" in run.comments[0]


def test_a_leftover_after_the_second_round_holds_the_pr_and_no_third_round_runs(
    tmp_path,
):
    survivor = _finding("still off by one", severity="medium", confidence=0.8)
    reports = fixed_review(survivor) + [
        _report(f"Fixed again. {PR}"),
        _findings(survivor),
    ]
    pipeline, run = _pipeline(tmp_path, reports, heads=HEADS)
    final = pipeline.run_all()
    assert _phases(run).count("fix") == 2
    assert final["result"].startswith("needs input:")
    assert "still off by one (scripts/x.py)" in final["result"]
    assert run.lands == []
    assert _record(tmp_path)["fix_rounds"] == 2


def test_a_vacuous_test_leftover_alone_does_not_earn_a_second_round(tmp_path):
    vacuous = _finding("assertion cannot fail", severity="low", confidence=0.9)
    vacuous.update(category="test", subkind="vacuous")
    reports = fixed_review(vacuous) + [_report(f"Filed #9. {PR}")]
    pipeline, run = _pipeline(tmp_path, reports, heads=HEADS)
    pipeline.run_all()
    assert _phases(run).count("fix") == 1
    assert _record(tmp_path)["fix_rounds"] == 1


def test_a_second_round_is_also_sent_the_vacuous_test_the_first_one_left(tmp_path):
    survivor = _finding("still off by one", severity="medium", confidence=0.8)
    vacuous = _finding("assertion cannot fail", severity="low", confidence=0.9)
    vacuous.update(category="test", subkind="vacuous")
    reports = fixed_review(survivor, vacuous) + [
        _report(f"Fixed again. {PR}"),
        _findings(vacuous),
    ]
    pipeline, run = _pipeline(tmp_path, reports, heads=HEADS)
    pipeline.run_all()
    assert "assertion cannot fail" in run.claude[4][1]
    (left,) = _record(tmp_path)["remaining"]
    assert left["title"] == "assertion cannot fail"
