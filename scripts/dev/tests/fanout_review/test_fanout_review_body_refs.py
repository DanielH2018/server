"""A PR body whose closing keyword `land.sh` would refuse is rewritten before the landing.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_body_refs.py
"""

from _review_fakes import PR, _pipeline, _report
from dev.fanout_lib.target import Target

# Two bodies `land.sh` refused, cut to the lines that matter.
BULLET = "Closes #11631\n\n- This PR fixes #11631.\n"
HEADING = "Closes #1345\n\n### Why the two fixes #11620 proposes are not in this PR\n"
REWRITTEN = (
    "Closes #1345\n\n### Why the two changes #11620 proposes are not in this PR\n"
)


def _reviewed(*after):
    review = {"summary": "", "findings": [], "operator_ruling": ""}
    return [_report(f"Opened {PR}"), _report(structured=review), *after]


def _phases(run):
    return [phase for *_, phase in run.claude]


def test_a_stray_keyword_is_rewritten_by_the_implementer_and_the_pr_lands(tmp_path):
    pipeline, run = _pipeline(tmp_path, _reviewed(_report(f"Rewrote it. {PR}")))
    run.pr_body, run.pr_body_fixed = HEADING, REWRITTEN
    pipeline.run_all()
    assert _phases(run) == ["implement", "review", "body-fix"]
    [(argv, prompt, _)] = [c for c in run.claude if c[2] == "body-fix"]
    assert "--resume" in argv
    assert "### Why the two fixes #11620 proposes are not in this PR" in prompt
    assert run.lands[0][0].endswith("land.sh")
    assert pipeline.record.stray_refs == [HEADING.splitlines()[-1]]
    assert pipeline.record.land_hold == ""


def test_a_body_still_stray_after_the_resume_ends_needs_input_and_lands_nothing(
    tmp_path,
):
    pipeline, run = _pipeline(tmp_path, _reviewed(_report(f"Done. {PR}")))
    run.pr_body = BULLET
    final = pipeline.run_all()
    assert run.lands == []
    assert final["result"].startswith("needs input: the PR body carries a closing")
    assert "- This PR fixes #11631." in final["result"]
    assert pipeline.record.outcome == "needs-input"


def test_a_clean_body_adds_no_phase(tmp_path):
    pipeline, run = _pipeline(tmp_path, _reviewed())
    pipeline.run_all()
    assert _phases(run) == ["implement", "review"]
    assert pipeline.record.stray_refs == []


def test_a_daniel_server_batch_rewrites_the_body_before_its_report(tmp_path):
    """No `land_draft` runs here: the orchestrator's `land.sh` reads the body later."""
    other = Target("DanielH2018/dotfiles", "/home/ubuntu/dotfiles", "origin/main")
    reports = _reviewed(_report(f"Rewrote it. {PR}"))
    pipeline, run = _pipeline(tmp_path, reports, host="daniel-server", target=other)
    run.pr_body, run.pr_body_fixed = HEADING, REWRITTEN
    assert pipeline.run_all()["result"] == f"Opened {PR}"
    assert _phases(run) == ["implement", "review", "body-fix"]
