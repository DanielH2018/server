"""The review pipeline's one resume for a landing that ends `merge-conflict`.

The fake runner answers `git merge-tree` with `run.conflicts`, and each landing's log ends on
the next of `run.verdicts`.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_conflict.py
"""

import json
import subprocess
from datetime import UTC, datetime

import pytest

from _review_fakes import (
    PR,
    Killed,
    _finding,
    _pipeline,
    _report,
    kill_in,
    saved_review,
)
from dev.fanout_lib import review_unit
from dev.fanout_lib.launch import RESUME_FLAG, RESUME_REQUEST, REVIEW_RUNTIME_MAX_S
from dev.fanout_lib.review.review_land import LAND_MARGIN_S
from dev.fanout_lib.review_stats import load, summarize

CONFLICT = (
    "VERDICT: merge-conflict (PR #4000 conflicts with master — rebase it, push, "
    "then re-run this)"
)
FILES = ["docs/services/airflow-warehouse.md", "scripts/x.py"]
NAMED = "Conflicting files: docs/services/airflow-warehouse.md, scripts/x.py."
CLEAN = _report(structured={"summary": "", "findings": []})
LANDABLE = {
    "headRefName": "worktree-fanout-1345",
    "baseRefName": "master",
    "isCrossRepository": False,
    "author": {"login": "DanielH2018"},
    "files": [{"path": "docs/deploy/landing/landing.md"}],
    "body": "",
}


def _conflicted(tmp_path, verdicts, resolution_review=CLEAN, **kwargs):
    """A batch with a clean review whose landings end on `verdicts`, then settle."""
    reports = [
        _report(f"Opened {PR}"),
        CLEAN,
        _report(f"Rebased onto master. {PR}"),
        resolution_review,
    ]
    pipeline, run = _pipeline(tmp_path, reports, **kwargs)
    run.verdicts, run.conflicts = list(verdicts), FILES
    # cc-wait exits 1 for a landing that failed, and 0 once one settles.
    run.waits = [1] * len(verdicts) + [0]
    return pipeline, run


def _phases(run):
    return [phase for _, _, phase in run.claude]


def _landings(run):
    return [c for c in run.lands if c[0].endswith("land.sh")]


def test_a_merge_conflict_resumes_the_implementer_once_and_lands_the_reviewed_resolution(
    tmp_path,
):
    pipeline, run = _conflicted(tmp_path, [CONFLICT])
    final = pipeline.run_all()
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert _phases(run) == ["implement", "review", "conflict", "review"]
    argv, prompt, _ = run.claude[2]
    assert argv[-2:] == ["--resume", "sid-1"]
    assert CONFLICT in prompt and all(f"`{name}`" in prompt for name in FILES)
    assert "git rebase origin/master" in prompt and "--force-with-lease" in prompt
    # The reviewer is pointed at what the rebase changed between the reviewed head and the new one.
    assert "git range-diff base0..aaa base0..bbb" in run.claude[3][1]
    assert len(_landings(run)) == 2
    # The files are read against the base as fetched after the landing, one path per line.
    merge_tree = ["merge-tree", "--write-tree", "--name-only", "--no-messages"]
    asked = run.git.index([*merge_tree, "origin/master", "HEAD"])
    assert ["fetch", "--quiet", "origin", "master"] in run.git[asked - 1 : asked]


def test_a_daniel_server_resolution_the_lander_rule_holds_is_not_landed_again(
    tmp_path,
):
    pipeline, run = _conflicted(
        tmp_path, [CONFLICT], host="daniel-server", heads=("bbb", "ddd")
    )
    run.draft, run.pr_fields = True, LANDABLE
    run.pr_fields_fixed = {
        **LANDABLE,
        "files": [{"path": "scripts/deploy_tools/land.sh"}],
    }
    final = pipeline.run_all()
    assert final["result"].startswith(
        f"needs input: the conflict resolution of {PR} passed its review at head ddd, "
        "and the pipeline did not land it: it changes the lander's own surface"
    )
    assert _phases(run).count("conflict") == 1 and len(_landings(run)) == 1


def test_a_second_conflict_ends_needs_input_naming_the_files(tmp_path):
    pipeline, run = _conflicted(tmp_path, [CONFLICT, CONFLICT])
    final = pipeline.run_all()
    assert final["result"].startswith(
        f"needs input: the landing of {PR} stopped short on a merge conflict, again "
        f"after the one resume for it. {NAMED}\n"
    )
    assert _phases(run).count("conflict") == 1 and len(_landings(run)) == 2


def test_a_conflict_with_too_little_run_time_left_resumes_nobody(tmp_path):
    now = [0.0]
    pipeline, run = _conflicted(tmp_path, [CONFLICT], clock=lambda: now[0])
    inner = pipeline.run

    def landing_spends_the_margin(argv, stdin):
        if "cc-wait" in argv:
            now[0] = REVIEW_RUNTIME_MAX_S - LAND_MARGIN_S + 1
        return inner(argv, stdin)

    pipeline.run = landing_spends_the_margin
    final = pipeline.run_all()
    assert final["result"].startswith(
        f"needs input: the landing of {PR} stopped short on a merge conflict, with too "
        f"little of the unit's run time left to resolve it and land again. {NAMED}\n"
    )
    assert _phases(run) == ["implement", "review"] and len(_landings(run)) == 1


@pytest.mark.parametrize(
    ("resolution_review", "starts"),
    [
        (
            _report(
                structured={
                    "summary": "",
                    "findings": [_finding("The rebase dropped master's retry")],
                }
            ),
            "needs input: the review left a confident medium-or-worse finding after the "
            "conflict resolution, so the PR was not landed: The rebase dropped",
        ),
        (
            _report(is_error=True),
            "needs input: the review of the conflict resolution did not complete",
        ),
    ],
    ids=["a-confident-finding", "a-failed-review"],
)
def test_a_resolution_no_reviewer_passed_is_not_landed(
    tmp_path, resolution_review, starts
):
    pipeline, run = _conflicted(tmp_path, [CONFLICT], resolution_review)
    final = pipeline.run_all()
    assert final["result"].startswith(starts), final["result"]
    assert len(_landings(run)) == 1


@pytest.mark.parametrize(
    ("heads", "pushed"),
    [(("aaa",), True), (("aaa", "zzz"), False)],
    ids=["no-new-commit", "a-commit-left-unpushed"],
)
def test_a_resume_that_pushes_no_new_head_is_not_reviewed_or_landed_again(
    tmp_path, heads, pushed
):
    pipeline, run = _conflicted(tmp_path, [CONFLICT], heads=heads)
    run.resolution_pushed = pushed
    final = pipeline.run_all()
    assert final["result"].startswith(
        f"needs input: the landing of {PR} stopped short on a merge conflict, and the "
        f"one resume for it pushed no new head. {NAMED}\n"
    )
    assert _phases(run) == ["implement", "review", "conflict"]
    assert len(_landings(run)) == 1


def _ended(tmp_path, **kwargs):
    """A batch whose unit has ended, with its first session on disk and a resolution to come."""
    reports = [_report(f"Rebased onto master. {PR}"), CLEAN]
    pipeline, run = _pipeline(tmp_path, reports, heads=("bbb",), **kwargs)
    # The last review read `aaa`, and the resolution leaves the worktree at `bbb`.
    run.given.append("aaa")
    saved_review(tmp_path, "aaa")
    first = _report(f"Opened {PR}", session="sid-9")
    (tmp_path / ".fanout" / "implement.json").write_text(json.dumps(first))
    run.conflicts = FILES
    request = {"pr": PR, "line": CONFLICT, "landed": ""}
    (tmp_path / RESUME_REQUEST).write_text(json.dumps(request))
    return pipeline, run


def test_a_resumed_unit_resumes_the_first_session_for_the_conflict_place_resume_named(
    tmp_path,
):
    pipeline, run = _ended(tmp_path)
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert _phases(run) == ["conflict", "review"]
    argv, prompt, _ = run.claude[0]
    assert argv[-2:] == ["--resume", "sid-9"]
    assert CONFLICT in prompt and "- `scripts/x.py`" in prompt
    assert len(_landings(run)) == 1
    assert pipeline.record.resumed


@pytest.mark.parametrize(
    "why",
    [
        {"review_error": "the review session failed (error)"},
        {"remaining": [_finding("Drops the lock")]},
    ],
    ids=["a-failed-review", "a-confident-finding"],
)
def test_a_held_pr_that_conflicts_is_not_resumed_before_a_person_lands_it(
    tmp_path, why
):
    pipeline, run = _ended(tmp_path)
    state = tmp_path / "state"
    saved = {"head": "aaa", "blocker": "needs input: the first hold.", **why}
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))
    result = review_unit.run(pipeline, [RESUME_FLAG])["result"]
    assert result.startswith("needs input: the first hold.")
    assert _phases(run) == [] and not _landings(run)
    # A record of this run would be the newest, and would hold nothing.
    assert len(list(state.iterdir())) == 1


def _killed_in_base_check(*_):
    raise Killed


def test_a_pr_whose_first_unit_was_killed_before_its_review_ended_is_not_resumed(
    tmp_path,
):
    first, _ = _pipeline(
        tmp_path, [_report(f"Opened {PR}")], base_check=_killed_in_base_check
    )
    with pytest.raises(Killed):
        first.run_all()
    second, run = _ended(tmp_path)
    result = review_unit.run(second, [RESUME_FLAG])["result"]
    assert result.startswith(
        "needs input: the batch's unit stopped before its review of the PR ended."
    )
    assert _phases(run) == [] and not _landings(run)


def test_a_resolution_whose_unit_was_killed_before_its_review_ended_is_not_landed(
    tmp_path,
):
    first, run = _conflicted(tmp_path, [CONFLICT])
    kill_in(first, run, "conflict")
    with pytest.raises(Killed):
        first.run_all()
    second, run = _ended(tmp_path)
    result = review_unit.run(second, [RESUME_FLAG])["result"]
    assert result.startswith(
        "needs input: the batch's unit stopped before its review of the conflict "
        "resolution ended."
    )
    assert not _landings(run)


def test_a_pr_killed_in_its_landing_after_a_clean_review_is_resumed(tmp_path):
    first, _ = _pipeline(tmp_path, [_report(f"Opened {PR}"), CLEAN])
    inner = first.run

    def killed_in_landing(argv, stdin):
        if any(str(arg).endswith("land.sh") for arg in argv):
            raise Killed
        return inner(argv, stdin)

    first.run = killed_in_landing
    with pytest.raises(Killed):
        first.run_all()
    second, run = _ended(tmp_path)
    final = review_unit.run(second, [RESUME_FLAG])
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert len(_landings(run)) == 1


def test_a_finished_batch_leaves_one_record_that_counts_once_and_holds_nothing(
    tmp_path,
):
    saves = []

    def a_minute_later():
        saves.append(datetime(2026, 12, 4, 0, len(saves), tzinfo=UTC))
        return saves[-1]

    pipeline, _ = _conflicted(tmp_path, [CONFLICT])
    pipeline.now = a_minute_later
    pipeline.run_all()
    (path,) = (tmp_path / "state").glob("1345-*")
    assert len(saves) > 1
    assert path.name == f"1345-{saves[-1]:%Y%m%dT%H%M%SZ}.json"
    (record,) = load([tmp_path / "state"])
    assert record["review_error"] == "" and record["outcome"] == "pr"
    assert summarize([record])["batches"] == 1


def test_a_pr_head_unread_after_a_pushed_rebase_holds_the_pr(tmp_path):
    first, run = _ended(tmp_path)
    inner = first.run

    def unanswered(argv, stdin):
        if argv[-2:] == ["--json", "headRefOid"]:
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        return inner(argv, stdin)

    first.run = unanswered
    result = review_unit.run(first, [RESUME_FLAG])["result"]
    assert result.startswith(
        "needs input: the PR's head could not be read after the conflict resume"
    )
    assert "A person must review the resolution at head bbb" in result
    assert _phases(run) == ["conflict"] and not _landings(run)
    second, run = _ended(tmp_path)
    assert review_unit.run(second, [RESUME_FLAG])["ran_nothing"]
    assert not _landings(run)


def test_a_resumed_pr_the_lander_rule_holds_ends_reviewed_and_unlanded(tmp_path):
    pipeline, run = _ended(tmp_path, host="daniel-server")
    run.pr_fields = {**LANDABLE, "files": [{"path": "scripts/deploy_tools/land.sh"}]}
    final = review_unit.run(pipeline, [RESUME_FLAG])
    assert final["result"].startswith(
        f"needs input: the conflict resolution of {PR} passed its review at head bbb, "
        "and the pipeline did not land it: it changes the lander's own surface"
    )
    assert final["result"].endswith(
        "Land it with `land.sh --pr 4000 --arm-merge --await-merge --detach && "
        f"cc-wait land 4000`.\n{PR}"
    )
    assert _phases(run) == ["conflict", "review"] and not _landings(run)


def test_a_resumed_pr_with_an_open_question_names_the_operator_step_not_land_sh(
    tmp_path,
):
    pipeline, run = _ended(tmp_path, host="daniel-server")
    run.pr_fields = {**LANDABLE, "files": [{"path": "scripts/deploy_tools/land.sh"}]}
    state = tmp_path / "state"
    saved = {"head": "aaa", "operator_ask": "Rule on the grant."}
    (state / "1345-20261204T000000Z.json").write_text(json.dumps(saved))
    result = review_unit.run(pipeline, [RESUME_FLAG])["result"]
    assert result.startswith("needs input: pass its operator step to the operator")
    assert result.index("Rule on the grant.") < result.index("own surface")
    assert "land.sh --pr" not in result and not _landings(run)
