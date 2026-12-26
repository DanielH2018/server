"""The review pipeline's own landing: land.sh run once, the model resumed on need.

The fake runner answers `bash -l` with a scripted landing: land.sh writes a log ending on
`run.verdict`, and cc-wait exits with each of `run.waits` in turn.

Run: uv run pytest scripts/dev/tests/fanout_review/test_fanout_review_land.py
"""

import json
import subprocess

import pytest

from _review_fakes import PR, FakeRunner, _finding, _pipeline, _report
from deploy_tools.land_lib.detach import batch_log_dir
from deploy_tools.land_lib.ledger import Ledger, result_line
from deploy_tools.land_lib import pr_lock
from deploy_tools.land_lib.outcome import VERDICTS, Cause, Outcome
from deploy_tools.promote_lib.wait import hold_owner
from dev.fanout_lib.land_result import FINISHED_VERDICTS
from dev.fanout_lib.target import Target
from dev.fanout_lib.review.review_land import (
    _fresh_checkout,
    LAND_RETRY_PAUSE_S,
    MERGE_CONFLICT,
    PR_CI_RED,
    RESUME_VERDICTS,
    land,
)

CLEAN = _report(structured={"summary": "", "findings": []})
EARLIER = "https://github.com/DanielH2018/server/pull/7295"
EARLIER_ROW = {"url": EARLIER, "number": 7295, "state": "MERGED"}


def _clean_review():
    return [
        _report(f"Opened {PR}"),
        _report(structured={"summary": "", "findings": []}),
        _report(f"Applied it. {PR}"),
    ]


def test_a_no_pr_batch_citing_its_branchs_merged_pr_starts_no_landing(tmp_path):
    """A relaunch reuses the branch name, so the earlier launch's merged PR is on it."""
    pipeline, run = _pipeline(tmp_path, [_report(f"Already fixed by {EARLIER}.")])
    run.branch_prs = [EARLIER_ROW]
    final = pipeline.run_all()
    assert run.lands == []
    assert [phase for _, _, phase in run.claude] == ["implement"]
    assert final["result"] == f"Already fixed by {EARLIER}."
    (record,) = (tmp_path / "state").glob("1345-*.json")
    assert json.loads(record.read_text())["outcome"] == "no-pr"


def test_a_batchs_own_pr_lands_though_its_text_cites_an_earlier_merged_one_first(
    tmp_path,
):
    reports = _clean_review()
    reports[0] = _report(f"{EARLIER} missed a case, so I opened {PR}")
    pipeline, run = _pipeline(tmp_path, reports)
    run.branch_prs = [EARLIER_ROW, {"url": PR, "number": 4000, "state": "OPEN"}]
    pipeline.run_all()
    (argv, *_) = run.lands
    assert argv[argv.index("--pr") + 1] == "4000"


def test_a_settled_landing_ends_the_batch_without_resuming_the_implementer(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    final = pipeline.run_all()
    assert final["result"] == f"VERDICT: settled (deployed)\n{PR}"
    assert [phase for _, _, phase in run.claude] == ["implement", "review"]
    (record,) = (tmp_path / "state").glob("1345-*.json")
    assert json.loads(record.read_text())["verdict"] == "VERDICT: settled (deployed)"


def _fixed_but_never_pushed(tmp_path, delta=CLEAN, **kwargs):
    """A fix round and `delta`'s review of it, with the PR still at the first head."""
    found = _report(structured={"summary": "", "findings": [_finding("off by one")]})
    reports = [_report(f"Opened {PR}"), found, _report(f"Fixed. {PR}"), delta]
    pipeline, run = _pipeline(tmp_path, reports, **kwargs)
    run.fix_round_pushed = False
    run.draft = True
    # A run would register at once, so a pipeline that marked the draft ready would go on.
    run.ci_runs = [[1], [1, 2]]
    return pipeline, run


def test_a_fix_that_was_never_pushed_is_not_landed(tmp_path):
    pipeline, run = _fixed_but_never_pushed(tmp_path)
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: ")
    assert "aaa" in result and "bbb" in result and str(tmp_path) in result
    assert "land.sh --pr 4000" in result
    # Marking the draft ready would start CI on the head no review read.
    assert run.lands == [] and run.readied == [] and pipeline.record.person_lands


def test_an_unpushed_fix_whose_review_failed_is_pushed_before_it_is_reviewed(tmp_path):
    pipeline, run = _fixed_but_never_pushed(tmp_path, delta=_report(is_error=True))
    result = pipeline.run_all()["result"]
    assert "the PR's head is at aaa, not bbb. Push " in result
    push, review = result.index(f"Push {tmp_path} "), result.index("review the diff")
    assert push < review < result.index("land.sh --pr 4000")
    # A count, because the finding's title may not be public.
    assert "unjudged findings (1," in result and "off by one" not in result
    assert run.lands == []


def test_a_hold_on_a_pr_whose_body_cannot_be_read_names_no_landing_command(tmp_path):
    pipeline, run = _fixed_but_never_pushed(tmp_path)
    run.pr_body = None
    result = pipeline.run_all()["result"]
    assert "the PR body could not be read" in result
    assert "land.sh" not in result and run.lands == []


def test_an_unpushed_fix_with_an_open_question_names_the_operator_step(tmp_path):
    pipeline, run = _fixed_but_never_pushed(tmp_path)
    pipeline.record.operator_ask = "Rule on the grant."
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: pass its operator step to the operator")
    assert "Rule on the grant." in result
    assert f"Push {tmp_path} to the PR's branch" in result
    assert "land.sh" not in result and run.lands == []


def test_another_repos_fix_that_was_never_pushed_is_not_done(tmp_path):
    other = Target("DanielH2018/dotfiles", "/home/ubuntu/dotfiles", "origin/main")
    pipeline, _ = _fixed_but_never_pushed(tmp_path, target=other)
    result = pipeline.run_all()["result"]
    assert result.startswith("needs input: ")
    assert "aaa" in result and "bbb" in result and str(tmp_path) in result
    assert "land.sh" not in result


def test_a_pr_whose_head_cannot_be_read_is_not_landed(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    inner = pipeline.run

    def unanswered(argv, stdin):
        if argv[-2:] == ["--json", "headRefOid"]:
            return subprocess.CompletedProcess(argv, 1, "", "HTTP 502")
        return inner(argv, stdin)

    pipeline.run = unanswered
    assert "the PR's head could not be read" in pipeline.run_all()["result"]
    assert run.lands == []


def test_a_draft_is_landed_as_a_draft_with_no_ci_wait_before_it(tmp_path):
    """`land.sh` marks the draft ready or tests it in a landing batch, so no run comes first."""
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.draft = True
    # A run would register at once, so a pipeline that marked the draft ready would go on.
    run.ci_runs = [[1], [1, 2]]
    pipeline.run_all()
    assert run.readied == [] and run.ci_calls == []
    assert [c[0].endswith("land.sh") for c in run.lands] == [True, False]


def test_a_needs_manual_apply_verdict_resumes_the_implementer_with_the_log(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.verdict = "VERDICT: needs-manual-apply (run initial_setup.yml --tags dns)"
    final = pipeline.run_all()
    assert final["result"] == f"Applied it. {PR}"
    argv, prompt, phase = run.claude[-1]
    assert phase == "apply" and argv[-2:] == ["--resume", "sid-1"]
    assert run.verdict in prompt and "waiting for CI" in prompt
    # The review brief never carried the apply-owed section, so the prompt does.
    assert "MANUAL APPLY PENDING" in prompt
    assert f'--log-dir "{batch_log_dir(tmp_path)}"' in prompt


def test_the_re_land_a_resumed_implementer_gets_runs_land_sh_from_the_fresh_checkout(
    tmp_path,
):
    """A re-land from the batch worktree's stale copy is refused by land.sh."""
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.verdict = "VERDICT: unhealthy (rollout stuck)"
    pipeline.run_all()
    _, prompt, phase = run.claude[-1]
    assert phase == "apply"
    checkout_land_sh = str(_checkout(tmp_path) / "scripts/deploy_tools/land.sh")
    assert f"{checkout_land_sh} --pr 4000 --detach" in prompt
    assert "./scripts/deploy_tools/land.sh" not in prompt
    assert run.lands[0][0] == checkout_land_sh
    added = ["worktree", "add", "--detach", str(_checkout(tmp_path)), "origin/master"]
    assert added in run.git
    # The resumed implementer is done with the checkout, so it is removed after the resume.
    removed = ["worktree", "remove", "--force", str(_checkout(tmp_path))]
    assert removed in run.git[run.git.index(added) :]


def test_a_wait_that_runs_out_is_resumed_without_starting_a_second_landing(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.waits = [75, 75, 0]
    pipeline.run_all()
    assert [c[0].endswith("land.sh") for c in run.lands] == [True, False, False, False]


def test_a_landing_still_running_at_the_deadline_names_the_wait_to_resume(tmp_path):
    now = [0.0]
    pipeline, run = _pipeline(tmp_path, _clean_review(), clock=lambda: now[0])
    run.waits = [75]

    def first_wait_outlasts_the_unit(argv, stdin):
        if "cc-wait" in argv and "gh-ci" not in argv:
            now[0] = float(10**6)
        return run(argv, stdin)

    pipeline.run = first_wait_outlasts_the_unit
    final = pipeline.run_all()
    assert len(run.lands) == 2
    assert final["result"].startswith("needs input: the landing of")
    assert f"cc-wait land 4000 --log-dir {batch_log_dir(tmp_path)}" in final["result"]


def test_every_verdict_the_review_acts_on_is_one_land_sh_emits():
    acted_on = RESUME_VERDICTS | FINISHED_VERDICTS | {PR_CI_RED, MERGE_CONFLICT}
    assert acted_on <= VERDICTS, sorted(acted_on - VERDICTS)


def test_a_land_sh_refusal_is_needs_input_with_its_output(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.land_rc = 1
    final = pipeline.run_all()
    assert final["result"].startswith("needs input: land.sh printed no VERDICT")
    assert "refused: bad body" in final["result"]
    assert len(run.lands) == 1
    assert "apply" not in [phase for _, _, phase in run.claude]


def test_a_start_refused_for_a_live_landing_parks_and_resumes_no_one(tmp_path):
    ledger = Ledger(pr="4000", t_start=0.0)
    ledger.cause = Cause.LANDING_LIVE
    holder = pr_lock.Holder("daniel-box", "41", "ubuntu", "/tmp/land4000-1.log")
    refused = Outcome(75, holder.refusal("4000", "daniel-box"), "refused")
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.land_rc = 75
    run.land_out = (
        f"{result_line(ledger, refused)}\nVERDICT: refused ({refused.detail})\n"
    )

    final = pipeline.run_all()

    assert final["result"].startswith(
        "parked: another landing has it, so none started; do not re-land ("
    )
    assert "cc-wait land 4000 --log /tmp/land4000-1.log" in final["result"]
    assert len(run.lands) == 1
    assert [phase for _, _, phase in run.claude] == ["implement", "review"]


HELD = "a" * 40
MERGED = "b" * 40
RE_LAND = "land.sh --pr 4000 --arm-merge --await-merge --detach && cc-wait land 4000"


def _landing_log(verdict: str, rc: int, detail: str, hold: str = "") -> str:
    """The last two lines land.sh prints for a PR whose own service is `bento-pdf`."""
    ledger = Ledger(pr="4000", t_start=0.0)
    if hold:
        ledger.merge_sha, ledger.cause = MERGED, Cause.PROMOTE_HELD
        ledger.hold_sha = hold.partition(" ")[0]
        ledger.hold_owner = hold_owner(hold, ["bento-pdf"])
    outcome = Outcome(rc, detail, verdict)
    return f"{result_line(ledger, outcome)}\nVERDICT: {verdict} ({detail})"


@pytest.mark.parametrize(
    ("log", "wait_rc", "resumed", "starts"),
    [
        (
            _landing_log("deploy-failed", 1, "held", f"{HELD} failed=texbrain"),
            1,
            False,
            f"parked: merged, unverified behind DEPLOY_HOLD {HELD}; "
            "re-land after cc-wait landing-clear\n",
        ),
        (
            _landing_log("deploy-failed", 1, "held", HELD),
            1,
            False,
            f"parked: merged, unverified behind DEPLOY_HOLD {HELD}; "
            "re-land after cc-wait landing-clear; unattributed, so the root coordinator",
        ),
        (
            _landing_log("deploy-failed", 1, "held", f"{HELD} failed=bento-pdf"),
            1,
            True,
            "Applied it.",
        ),
        (
            # cc-wait reports land.sh's exit 75 as its own 3.
            _landing_log("refused", 75, "DEPLOY_HOLD holds; nothing is merged"),
            3,
            False,
            "parked: refused before merge (DEPLOY_HOLD holds; nothing is merged); "
            f"re-land with {RE_LAND}\n",
        ),
    ],
    ids=[
        "another-prs-hold",
        "a-hold-with-no-names",
        "its-own-hold",
        "refused-pre-merge",
    ],
)
def test_only_a_hold_on_the_prs_own_services_resumes_the_implementer(
    tmp_path, log, wait_rc, resumed, starts
):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.verdict, run.waits = log, [wait_rc]
    final = pipeline.run_all()
    assert final["result"].startswith(starts), final["result"]
    phases = [phase for _, _, phase in run.claude]
    assert phases == ["implement", "review", *(["apply"] if resumed else [])]


def test_a_give_up_verdict_is_needs_input_and_resumes_nobody(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.verdict = "VERDICT: ci-red (master CI failed on abc)"
    run.waits = [1]
    final = pipeline.run_all()
    assert final["result"].startswith("needs input: the landing of")
    assert run.verdict in final["result"]
    assert "apply" not in [phase for _, _, phase in run.claude]


def test_a_deferred_landing_is_finished_though_cc_wait_exits_4(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    run.verdict = "VERDICT: deferred (the next tick applies it)"
    run.waits = [4]
    assert pipeline.run_all()["result"] == f"{run.verdict}\n{PR}"


def _checkout(tmp_path):
    return tmp_path / ".fanout" / "land-checkout-4000"


def test_land_sh_runs_from_a_fresh_checkout_of_the_base_not_the_batch_worktree(
    tmp_path,
):
    """The batch worktree is branched at launch, so its landing code goes stale."""
    pipeline, run = _pipeline(tmp_path, _clean_review())
    pipeline.run_all()
    (argv, *_) = run.lands
    assert argv[0] == str(_checkout(tmp_path) / "scripts/deploy_tools/land.sh")
    fetch = ["fetch", "--no-auto-maintenance", "--quiet", "origin", "master"]
    assert fetch in run.git
    added = ["worktree", "add", "--detach", str(_checkout(tmp_path)), "origin/master"]
    assert added in run.git
    # The landing ended, so nothing reads the checkout and it is removed.
    removed = ["worktree", "remove", "--force", str(_checkout(tmp_path))]
    assert run.git.index(removed, run.git.index(added)) > run.git.index(added)


def test_a_landing_still_running_keeps_its_checkout(tmp_path):
    now = [0.0]
    pipeline, run = _pipeline(tmp_path, _clean_review(), clock=lambda: now[0])
    run.waits = [75]

    def first_wait_outlasts_the_unit(argv, stdin):
        if "cc-wait" in argv and "gh-ci" not in argv:
            now[0] = float(10**6)
        return run(argv, stdin)

    pipeline.run = first_wait_outlasts_the_unit
    pipeline.run_all()
    removed = ["worktree", "remove", "--force", str(_checkout(tmp_path))]
    added = ["worktree", "add", "--detach", str(_checkout(tmp_path)), "origin/master"]
    assert removed not in run.git[run.git.index(added) :]


def test_a_checkout_that_cannot_be_made_is_needs_input_and_starts_no_landing(tmp_path):
    pipeline, run = _pipeline(tmp_path, _clean_review())
    inner = pipeline.run

    def add_fails(argv, stdin):
        if argv[-5:-2] == ["worktree", "add", "--detach"]:
            return subprocess.CompletedProcess(argv, 128, "", "fatal: no space left")
        return inner(argv, stdin)

    pipeline.run = add_fails
    final = pipeline.run_all()
    assert run.lands == []
    assert final["result"].startswith("needs input: land.sh printed no VERDICT")
    assert "fatal: no space left" in final["result"]


RACE = "error: fetching ref refs/remotes/origin/master failed: incorrect old value provided"


def _fetch_outcomes(*results):
    """A runner whose fetches return `results` in turn and whose other git calls succeed."""
    pending = list(results)
    calls = []

    def run(argv, stdin):
        calls.append(argv)
        if "fetch" in argv:
            return pending.pop(0)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return run, calls


def test_a_fetch_that_loses_the_race_for_origin_master_is_retried(tmp_path):
    run, calls = _fetch_outcomes(
        subprocess.CompletedProcess([], 1, "", RACE),
        subprocess.CompletedProcess([], 0, "", ""),
    )
    path, why = _fresh_checkout(run, tmp_path, "origin/master", "4000")
    assert why == ""
    assert len([argv for argv in calls if "fetch" in argv]) == 2
    assert calls[-1][-5:] == ["worktree", "add", "--detach", str(path), "origin/master"]


def test_a_fetch_that_keeps_losing_the_race_gives_up_after_three_attempts(tmp_path):
    run, calls = _fetch_outcomes(*[subprocess.CompletedProcess([], 1, "", RACE)] * 3)
    _, why = _fresh_checkout(run, tmp_path, "origin/master", "4000")
    assert "incorrect old value provided" in why
    assert len([argv for argv in calls if "fetch" in argv]) == 3
    assert not any("add" in argv for argv in calls)


def test_any_other_fetch_error_is_returned_after_one_attempt(tmp_path):
    run, calls = _fetch_outcomes(
        subprocess.CompletedProcess([], 128, "", "fatal: unable to access remote")
    )
    _, why = _fresh_checkout(run, tmp_path, "origin/master", "4000")
    assert "unable to access remote" in why
    assert [argv for argv in calls if "fetch" in argv] == calls[-1:]


BEHIND = "LAND-RESULT: verdict=refused cause=checkout-behind exit=75 pr=4000 next=rerun"
APPROVAL = (
    "LAND-RESULT: verdict=refused cause=needs-approval exit=77 pr=4000 next=operator"
)


@pytest.mark.parametrize(
    ("result", "hours_left", "landings"),
    [(BEHIND, 9, 3), (BEHIND, 1, 1), (APPROVAL, 9, 1)],
    ids=["clears by itself", "too little time left", "waits on a person"],
)
def test_a_refusal_is_landed_again_only_while_it_can_clear_by_itself(
    tmp_path, result, hours_left, landings
):
    run = FakeRunner(tmp_path, [])
    run.verdicts = [f"{result}\nVERDICT: refused (x)"] * 2
    slept = []
    landing = land(
        run, tmp_path, PR, lambda: hours_left * 3600, "origin/master", slept.append
    )
    assert sum(argv[0].endswith("land.sh") for argv in run.lands) == landings
    assert slept == [LAND_RETRY_PAUSE_S] * (landings - 1)
    assert landing.verdict == ("settled" if landings == 3 else "refused")
