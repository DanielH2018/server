"""The review pipeline's landing of its draft, and its one resume for a red CI run.

The fake runner ends each landing on the next of `run.verdicts`, and answers the PR's
`statusCheckRollup` with `run.rollup` and a failed job's log with `run.job_logs`.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_ci.py
"""

import pytest

from _review_fakes import (
    LANDABLE,
    OWN_SURFACE,
    PR,
    _finding,
    _pipeline,
    _record,
    _report,
    fixed_review,
)
from dev.fanout_lib.account import AGENT, OWN
from dev.fanout_lib.review.review_ci import RERUN_POLL_S
from dev.fanout_lib.status import BLOCKER, PR_URL
from dev.fanout_lib.target import Target, server_target

JOB_URL = "https://github.com/DanielH2018/server/actions/runs/9/job/777"
PR_CI_RED = "VERDICT: pr-ci-red (PR #4000 cannot merge: its own CI is red)"


def _clean_review():
    return [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": []}),
    ]


def _red_landing(tmp_path, verdicts, **kwargs):
    """A batch whose landings end on `verdicts`, the first on a red `pytest` job."""
    reports = [*_clean_review(), _report(f"Fixed the weight record. {PR}")]
    pipeline, run = _pipeline(tmp_path, reports, **kwargs)
    run.verdicts = verdicts
    run.rollup = [
        {"name": "lint", "conclusion": "SUCCESS", "detailsUrl": JOB_URL},
        {"name": "pytest", "conclusion": "FAILURE", "detailsUrl": JOB_URL},
        {"name": "gitguardian", "conclusion": "CANCELLED", "detailsUrl": ""},
    ]
    run.job_logs = {"777": "collected 9 items\nFAILED test_x - no weight recorded\n"}
    run.failed_runs = [[8, 1], [9, 1]]
    return pipeline, run


def test_a_landing_that_ends_pr_ci_red_resumes_the_agent_once_then_lands(tmp_path):
    pipeline, run = _red_landing(tmp_path, [PR_CI_RED])
    run.fix_pushes = True
    final = pipeline.run_all()
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    argv, prompt, phase = run.claude[-1]
    assert phase == "ci-fix" and argv[-2:] == ["--resume", "sid-1"]
    assert PR_CI_RED in prompt and "no weight recorded" in prompt
    assert "gitguardian" not in prompt and "lint" not in prompt
    assert [c[0].endswith("land.sh") for c in run.lands] == [True, False, True, False]
    record = _record(tmp_path)
    assert record["ci_resumed"] is True
    assert record["ci_gate"] == "passed after one resume"
    assert record["outcome"] == "pr" and record["verdict"] == run.verdict
    # Re-running the old head's jobs could cancel the new head's run.
    assert run.reruns == []


def test_a_landing_still_pr_ci_red_after_its_resume_ends_needs_input(tmp_path):
    pipeline, run = _red_landing(tmp_path, [PR_CI_RED, PR_CI_RED])
    run.fix_pushes = True
    final = pipeline.run_all()
    blocker = "needs input: CI is red after one resume, so the PR needs a hand: pytest."
    assert final["result"].startswith(blocker)
    # `status` reads a PR URL in the text as `done`, ahead of a `needs input:` line.
    assert BLOCKER.search(final["result"]) and not PR_URL.search(final["result"])
    assert final["result"].endswith(PR.removeprefix("https://"))
    assert [p for _, _, p in run.claude].count("ci-fix") == 1
    assert len(run.lands) == 4
    record = _record(tmp_path)
    assert record["outcome"] == "needs-input" and record["blocker"] == blocker
    assert record["verdict"] == PR_CI_RED
    assert record["ci_gate"] == "failed after one resume: pytest"


def test_a_resume_that_pushes_nothing_re_runs_the_failed_jobs_before_the_landing(
    tmp_path,
):
    pipeline, run = _red_landing(tmp_path, [PR_CI_RED])
    pipeline.run_all()
    (rerun,) = run.reruns
    assert rerun[3:5] == ["9", "--failed"]
    record = _record(tmp_path)
    assert record["ci_rerun"] is True and record["outcome"] == "pr"
    assert record["ci_rerun_jobs"] == ["pytest"]
    assert (
        record["ci_gate"] == "passed after one resume and a re-run of the failed jobs"
    )


def test_a_re_run_that_never_registers_is_not_recorded_as_one(tmp_path):
    now, slept = [0.0], []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    pipeline, run = _red_landing(
        tmp_path, [PR_CI_RED, PR_CI_RED], clock=lambda: now[0], sleep=sleep
    )
    run.attempts = [1]
    final = pipeline.run_all()
    assert len(run.reruns) == 1 and RERUN_POLL_S in slept
    assert _record(tmp_path)["ci_rerun"] is False
    assert final["result"].startswith("needs input: CI is red after one resume,")


def test_an_agent_users_pr_the_server_lander_would_land_lands_as_a_draft(tmp_path):
    pipeline, run = _pipeline(
        tmp_path, _clean_review(), target=server_target(AGENT), heads=("bbb",)
    )
    run.pr_fields = LANDABLE
    pipeline.run_all()
    assert run.readied == []
    assert run.lands[0][0].endswith("land.sh")
    assert _record(tmp_path)["land_hold"]["text"] == ""


def test_an_operators_pr_on_the_landers_surface_lands_on_either_host(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review(), host="daniel-server")
    run.pr_fields = OWN_SURFACE
    pipeline.run_all()
    assert run.lands[0][0].endswith("land.sh")


@pytest.mark.parametrize(
    ("head", "pr_fields", "hold"),
    [
        (
            "bbb",
            OWN_SURFACE,
            "it changes the lander's own surface: scripts/deploy_tools/land.sh",
        ),
        # The fake's PR stays at `bbb` for the agent user's batch.
        ("aaa", LANDABLE, "the head moved from aaa"),
    ],
    ids=["own-surface", "head-moved"],
)
def test_an_agent_users_pr_the_pipeline_does_not_land_stays_a_draft(
    tmp_path, head, pr_fields, hold
):
    """The person who lands it gives it its one run: `land.sh` marks it ready at its turn."""
    pipeline, run = _pipeline(
        tmp_path, _clean_review(), target=server_target(AGENT), heads=(head,)
    )
    run.pr_fields = pr_fields
    assert pipeline.run_all()["result"] == f"Opened {PR}"
    assert run.readied == [] and run.lands == []
    record = _record(tmp_path)
    assert record["land_hold"]["text"] == hold and record["person_lands"] is True
    assert f"Not landed by the pipeline: {hold}." in run.comments[0]
    assert "It stays a draft" in run.comments[0]


@pytest.mark.parametrize("account", [AGENT, OWN])
def test_a_pr_held_for_its_findings_stays_a_draft(tmp_path, account):
    finding = _finding("Drops the lock", severity="critical", confidence=0.95)
    reports = [*fixed_review(finding), _report(f"Could not fix it. {PR}")]
    pipeline, run = _pipeline(tmp_path, reports, target=server_target(account))
    final = pipeline.run_all()
    assert BLOCKER.search(final["result"])
    assert run.readied == [] and run.lands == []
    assert "It stays a draft" in run.comments[0]


def test_a_ci_fix_that_reaches_the_landers_surface_is_left_for_a_person(tmp_path):
    pipeline, run = _red_landing(
        tmp_path, [PR_CI_RED], target=server_target(AGENT), heads=("bbb",)
    )
    run.pr_fields, run.pr_fields_fixed = LANDABLE, OWN_SURFACE
    run.fix_pushes = True
    final = pipeline.run_all()
    assert final["result"].startswith(
        "needs input: the CI fix left the PR for a person: it changes the lander's own"
    )
    assert [c[0].endswith("land.sh") for c in run.lands].count(True) == 1


def test_another_repos_batch_is_not_landed_or_checked_against_its_base(tmp_path):
    other = Target("DanielH2018/dotfiles", "/home/ubuntu/dotfiles", "origin/main")
    pipeline, run = _pipeline(
        tmp_path,
        _clean_review(),
        host="daniel-server",
        target=other,
        base_check=lambda *_: 1 / 0,
    )
    assert pipeline.run_all()["result"] == f"Opened {PR}"
    assert run.lands == []
    # The base check runs this repo's pytest configuration, so it never started here.
    assert _record(tmp_path)["base_error"] == ""
