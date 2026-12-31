"""A PR that waits on an operator ruling is landed by no pipeline and ruled ineligible.

The daniel-box path is the review pipeline's own landing (`review_ci.land_draft`); the
daniel-server path is `own_surface.pr_problems`, which `pipeline_lands` and the ruling timer ask.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_operator_hold.py
"""

import pytest

from _review_fakes import LANDABLE, PR, _pipeline, _report
from dev.fanout_lib import operator_hold, operator_waits, own_surface
from dev.fanout_lib.review.review_prompts import FINDINGS_SCHEMA

# A real body whose review asked for an operator ruling, cut to its first two paragraphs.
BODY_11429 = (
    "On 2026-12-04, at `126ae272`, the API server refused a ValidatingAdmissionPolicy in "
    "`cluster-base`, which held the tag and set DEPLOY_HOLD. Every offline test had passed "
    "it, because `cluster_dry_run.py` skipped every admission object. The pre-merge dry run "
    "now sends each policy with `kubectl create --dry-run=server`, so the API server "
    "validates the policy and compiles its CEL before the merge. Per the operator's ruling, "
    "the identity gets `create` on `validatingadmissionpolicies` and nothing more.\n\n"
    "**Held for a fresh operator ruling on the grant in "
    "`k8s/roles/cluster-base/templates/dryrun-rbac.yaml.j2`.** Review found that one reason "
    "given in the ruling on #11393 does not hold for that file. Do not land this PR until "
    "the operator rules again. Filed for later: #11427.\n"
)
# The same PR with no hold, describing the batch's `needs input:` line in passing.
CLEAN = (
    BODY_11429.split("\n\n")[0]
    + "\n\nA batch that cannot finish ends `needs input:` in `place status`.\n"
)


def _reviewed(ruling=""):
    review = {"summary": "", "findings": [], "operator_ruling": ruling}
    return [_report(f"Opened {PR}"), _report(structured=review)]


def test_the_11429_body_is_refused_on_the_daniel_box_path(tmp_path):
    pipeline, run = _pipeline(tmp_path, _reviewed())
    run.pr_body = BODY_11429
    final = pipeline.run_all()
    assert run.lands == []
    assert final["result"].startswith("needs input: operator ruling asked")
    assert pipeline.record.outcome == "needs-input"
    assert pipeline.record.land_hold.startswith(operator_hold.BODY)
    assert (
        f"Not landed by the pipeline: {pipeline.record.land_hold}." in run.comments[0]
    )


def test_an_operator_step_in_the_body_leads_the_hold_for_a_failed_review(tmp_path):
    pipeline, run = _pipeline(
        tmp_path, [_report(f"Opened {PR}"), _report(is_error=True)]
    )
    run.pr_body = BODY_11429
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: pass its operator step to the operator")
    assert result.index(operator_hold.BODY) < result.index(
        "the review did not complete"
    )
    assert "land.sh" not in result and run.lands == []


def test_a_clean_body_lands_on_both_paths(tmp_path):
    assert own_surface.pr_problems({**LANDABLE, "body": CLEAN}, "1345") == ""
    pipeline, run = _pipeline(tmp_path, _reviewed())
    run.pr_body = CLEAN
    pipeline.run_all()
    assert [c[0].endswith("land.sh") for c in run.lands] == [True, False]


def test_an_unreadable_body_is_refused_on_both_paths(tmp_path):
    held = own_surface.pr_problems({**LANDABLE, "body": None}, "1345")
    assert held == operator_hold.UNREAD
    pipeline, run = _pipeline(tmp_path, _reviewed())
    run.pr_body = None
    final = pipeline.run_all()
    assert run.lands == []
    assert operator_hold.UNREAD in final["result"]


def test_the_reviewers_operator_ruling_refuses_the_landing_and_reaches_the_lander(
    tmp_path,
):
    assert "operator_ruling" in FINDINGS_SCHEMA["required"]
    ask = "Rule again on the create grant in dryrun-rbac.yaml.j2."
    pipeline, run = _pipeline(tmp_path, _reviewed(ask))
    pipeline.run_all()
    assert run.lands == []
    assert pipeline.record.operator_ask == ask
    held = own_surface.pr_problems({**LANDABLE, "body": CLEAN}, "1345", review_ask=ask)
    assert held == operator_hold.REVIEW + ask


def test_an_agent_users_batch_lands_under_that_users_own_branch_and_login_only():
    # fact: docs/claude/sessions/claude-agent-user.md#The fan-out agent on daniel-server
    agent = {**LANDABLE, "body": CLEAN}
    assert own_surface.pr_problems(agent, "1345") == ""
    operators_login = {**agent, "author": {"login": "DanielH2018"}}
    assert "author" in own_surface.pr_problems(operators_login, "1345")
    operators_branch = {**agent, "headRefName": "worktree-fanout-1345"}
    assert "author" in own_surface.pr_problems(operators_branch, "1345")
    other = {**agent, "headRefName": "worktree-someone+fanout-1345"}
    assert "head branch" in own_surface.pr_problems(other, "1345")


def test_every_hold_reason_reads_as_an_operator_step():
    reasons = [
        operator_hold.hold(BODY_11429),
        operator_hold.hold(None),
        operator_hold.hold(CLEAN, "Rule on the grant."),
        operator_hold.hold("## Before merge\n- [ ] Operator ran the dry run\n"),
    ]
    assert [operator_waits.reason_of(r) for r in reasons] == ["operator-step"] * 4


@pytest.mark.parametrize(
    "body",
    [
        "## Before merge\n### Dry run\n- [ ] Operator ran it\n",
        "## Before merge\n```bash\n# run this first\n```\n- [ ] Operator ran it\n",
        "## Before merge\n```bash\n- [ ] Operator ran it\n",
        "# Before merge\n- [ ] Operator ran it\n",
    ],
    ids=["sub-heading", "comment-in-a-fence", "unclosed-fence", "own-page-title"],
)
def test_an_open_box_anywhere_under_an_operator_heading_holds(body):
    assert operator_hold.hold(body) == f"{operator_hold.BOX}'Before merge'"


@pytest.mark.parametrize(
    "body",
    [
        "# Tell the operator before merge\n## Tests\n- [ ] New tests pass\n",
        "## Before merge\n- [x] Ran it\n## Tests\n- [ ] New tests pass\n",
        "## Before merge\n```\n- [ ] an example box\n```\n",
    ],
    ids=["page-title-above", "next-section", "box-in-a-fence"],
)
def test_an_open_box_outside_an_operator_section_holds_nothing(body):
    assert operator_hold.hold(body) == ""


def test_a_question_the_implementer_ends_on_holds_the_pr_and_stays_off_its_comment(
    tmp_path,
):
    question = "needs input: may the token be readable by every pod?"
    reports = [_report(f"Opened {PR}\n{question}"), *_reviewed()[1:]]
    pipeline, run = _pipeline(tmp_path, reports)
    final = pipeline.run_all()
    assert run.lands == []
    assert final["result"].endswith(f"\n{question}")
    assert "readable by every pod" not in run.comments[0]
