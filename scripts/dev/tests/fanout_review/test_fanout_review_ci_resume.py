"""The resumed unit `place resume` starts for a landing that ended `pr-ci-red` after the batch.

The fake runner answers the PR's `statusCheckRollup` with `run.rollup`, its head with `bbb`
before the `ci-fix` phase and `ccc` after it when `run.fix_pushes`, and each landing's log with
the next of `run.verdicts`.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_ci_resume.py
"""

import json
import subprocess

import pytest

from _review_fakes import PR, Killed, _finding, _pipeline, _report, kill_in
from dev.fanout_lib import review_unit
from dev.fanout_lib.launch import RESUME_FLAG, RESUME_REQUEST

RED = "VERDICT: pr-ci-red (PR #4000 cannot merge: its own CI is red)"
JOB_URL = "https://github.com/DanielH2018/server/actions/runs/9/job/777"
CLEAN = _report(structured={"summary": "", "findings": []})


def _ended(tmp_path, reports, red=True, landed="20261204-000000", **kwargs):
    """A batch whose unit has ended, its first session on disk, and a red landing named."""
    pipeline, run = _pipeline(tmp_path, reports, heads=("bbb",), **kwargs)
    first = _report(f"Opened {PR}", session="sid-9")
    (tmp_path / ".fanout" / "implement.json").write_text(json.dumps(first))
    request = {"pr": PR, "line": RED, "landed": landed}
    (tmp_path / RESUME_REQUEST).write_text(json.dumps(request))
    if red:
        run.rollup = [
            {"name": "pytest", "conclusion": "FAILURE", "detailsUrl": JOB_URL}
        ]
        run.job_logs = {"777": "FAILED test_x.py::test_y - assert 1 == 2\n"}
    run.fix_pushes = True
    return pipeline, run


def _phases(run):
    return [phase for _, _, phase in run.claude]


def _landings(run):
    return [c for c in run.lands if c[0].endswith("land.sh")]


def test_a_red_landing_resumes_the_first_session_reviews_the_fix_and_lands(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed the test. {PR}"), CLEAN])
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert _phases(run) == ["ci-fix", "review"]
    argv, prompt, _ = run.claude[0]
    assert argv[-2:] == ["--resume", "sid-9"]
    assert RED in prompt and "assert 1 == 2" in prompt
    review = run.claude[1][1]
    assert "bbb..ccc --not base0`" in review and "- `pytest`" in review
    assert len(_landings(run)) == 1 and pipeline.record.resumed


def test_a_commit_pushed_after_the_last_review_is_in_the_ci_fixs_review(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    state = tmp_path / "state"
    state.mkdir()
    # The PR's head reads `bbb` before the fix.
    (state / "1345-20261204T000000Z.json").write_text(json.dumps({"head": "aaa"}))
    review_unit.run(pipeline, [RESUME_FLAG])
    assert _phases(run) == ["ci-fix", "review"]
    assert "aaa..ccc --not base0`" in run.claude[1][1]


def test_a_head_that_cannot_be_fetched_after_the_ci_fix_holds_the_pr(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    inner = pipeline.run

    def unfetched(argv, stdin):
        if "refs/pull/4000/head" in argv:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: no such ref")
        return inner(argv, stdin)

    pipeline.run = unfetched
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"].startswith(
        "needs input: the PR's head could not be fetched after the CI fix"
    )
    assert _phases(run) == ["ci-fix"] and not _landings(run)


def test_a_confident_finding_on_the_fix_holds_the_pr(tmp_path):
    held = _report(structured={"summary": "", "findings": [_finding("Test skipped")]})
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), held])
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"].startswith(
        "needs input: the review left a confident medium-or-worse finding after "
        "the CI fix, so the PR was not landed: Test skipped"
    )
    assert not _landings(run)


def _unreadable_head(pipeline, run):
    """Fail each read of the PR's head made after the `ci-fix` phase."""
    inner = pipeline.run

    def unanswered(argv, stdin):
        if argv[-2:] == ["--json", "headRefOid"] and "ci-fix" in _phases(run):
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        return inner(argv, stdin)

    pipeline.run = unanswered


def test_a_pr_head_unread_after_the_ci_fix_is_recorded_as_an_unread_fix(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    _unreadable_head(pipeline, run)
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"].startswith(
        "needs input: the PR's head could not be read after the CI fix"
    )
    assert "A person must review the PR's commits after bbb" in final["result"]
    assert not _landings(run)
    (record,) = (tmp_path / "state").glob("1345-*.json")
    assert json.loads(record.read_text())["review_error"].startswith("CI fix review: ")


def _held_ci_fix(tmp_path, red, landed):
    """A second resume of a batch whose first pushed a CI fix no reviewer finished reading."""
    pipeline, run = _ended(
        tmp_path, [_report(f"Fixed again. {PR}"), CLEAN], red=red, landed=landed
    )
    state = tmp_path / "state"
    state.mkdir()
    saved = {
        "head": "aaa",
        "review_error": "CI fix review: the review session failed (error)",
        "blocker": "needs input: the review of the CI fix did not complete (error).",
    }
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))
    return pipeline, run


@pytest.mark.parametrize("red", [False, True], ids=["ci-is-green", "ci-is-red"])
def test_a_ci_fix_no_review_passed_is_not_landed_by_a_second_resume(tmp_path, red):
    pipeline, run = _held_ci_fix(tmp_path, red, landed="20261203-235959")
    result = review_unit.run(pipeline, [RESUME_FLAG])["result"]
    assert result.startswith("needs input: the review of the CI fix did not complete")
    assert _phases(run) == [] and not _landings(run)


@pytest.mark.parametrize("phase", ["ci-fix", "review"])
def test_a_ci_fix_whose_unit_was_killed_before_its_review_ended_is_not_landed(
    tmp_path, phase
):
    first, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    kill_in(first, run, phase)
    with pytest.raises(Killed):
        review_unit.run(first, [RESUME_FLAG])
    second, run = _ended(tmp_path, [], red=False)
    report = review_unit.run(second, [RESUME_FLAG])
    assert report["result"].startswith(
        "needs input: the batch's unit stopped before its review of the CI fix ended."
    )
    assert report["ran_nothing"]
    assert _phases(run) == [] and not _landings(run)


def test_a_request_that_names_no_landing_time_leaves_the_pr_held(tmp_path):
    """A coordinator's checkout from before the field existed writes such a request."""
    pipeline, run = _held_ci_fix(tmp_path, red=False, landed="")
    (tmp_path / RESUME_REQUEST).write_text(json.dumps({"pr": PR, "line": RED}))
    report = review_unit.run(pipeline, [RESUME_FLAG])
    assert "no landing's time was found" in report["result"] and report["ran_nothing"]
    assert not _landings(run)


def test_a_held_pr_a_person_has_since_landed_by_hand_is_resumed(tmp_path):
    pipeline, run = _held_ci_fix(tmp_path, red=True, landed="20261204-000001")
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert _phases(run) == ["ci-fix", "review"] and len(_landings(run)) == 1


def test_a_second_red_landing_ends_needs_input_naming_the_checks(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    run.verdicts = [RED]
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"] == (
        f"needs input: CI is red again after the one resume for it: pytest.\n{PR}"
    )
    assert _phases(run).count("ci-fix") == 1 and len(_landings(run)) == 1


def test_a_head_ci_no_longer_reads_as_red_is_landed_with_no_resume(tmp_path):
    pipeline, run = _ended(tmp_path, [], red=False)
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert _phases(run) == [] and len(_landings(run)) == 1


def test_a_resumed_landing_keeps_the_first_reviews_operator_ruling(tmp_path):
    pipeline, run = _ended(tmp_path, [_report(f"Fixed. {PR}"), CLEAN])
    state = tmp_path / "state"
    state.mkdir()
    saved = {"head": "bbb", "operator_ask": "Rule on the grant."}
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert not _landings(run)
    assert "the review asks the operator to rule: Rule on the grant." in final["result"]


def test_a_ci_fix_on_a_pr_with_an_open_question_names_the_operator_step(tmp_path):
    pipeline, run = _ended(
        tmp_path, [_report(f"Fixed. {PR}"), CLEAN], host="daniel-server"
    )
    run.pr_fields = {
        "headRefName": "worktree-fanout-1345",
        "baseRefName": "master",
        "author": {"login": "DanielH2018"},
        "files": [{"path": "scripts/deploy_tools/land.sh"}],
    }
    state = tmp_path / "state"
    state.mkdir()
    saved = {"head": "bbb", "operator_ask": "Rule on the grant."}
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))
    result = review_unit.run(pipeline, [RESUME_FLAG])["result"]
    assert result.startswith("needs input: pass its operator step to the operator")
    assert "Rule on the grant." in result
    assert "land.sh --pr" not in result and not _landings(run)
