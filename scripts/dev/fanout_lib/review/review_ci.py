"""The review pipeline's landing of its own draft, and its one resume for a red CI run.

WHY. A check that runs only in CI, or in a suite the agent did not run, first shows up as
`pr-ci-red` at the landing. `review_land` runs `land.sh`, which waits for CI but ends
`pr-ci-red` on a red run, and `RESUME_VERDICTS` does not resume for it. This module gives a
batch one resume for a red run, after the review and its fix round.

WHERE THE RUN COMES FROM. `ci.yml` runs no job on a draft, and a review batch's PR stays one
until its landing. `land.sh` marks it ready, or a landing batch tests it with other drafts, so
no run is spent before the landing (`docs/deploy/ci/ci-throughput.md`, *Who opens a draft, and
what lands it*). The operator's daniel-box batch lands unless the pipeline holds it, and any
other batch lands when `pipeline_lands` passes it too. A PR the pipeline does not land stays a
draft with no run (`Record.person_lands`), and a person's `land.sh` marks it ready at its turn.

THE RE-RUN. A resume that pushes nothing leaves the failed run on the head, so the next landing
would read the same failure at once. The pipeline instead re-runs that run's failed jobs once
(`gh run rerun --failed`) before it lands again, because a resume that pushed nothing often
followed a flake that passes on a re-run of the same commit.

THE FAILURE the resumed implementer gets is read from the PR's `statusCheckRollup`: each failed
check's name and the tail of its job's log (`gh run view --job <id> --log-failed`). A failed
check with no job log, such as an external app's, is named with an empty tail.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass


from dev.fanout_lib.land_result import FINISHED_VERDICTS, reland_command
from dev.fanout_lib.review.batch_run import BatchRun
from dev.fanout_lib.review.body_refs import pr_body
from dev.fanout_lib.review.processes import Runner
from dev.fanout_lib.review.review_land import (
    LAND_MARGIN_S,
    PR_CI_RED,
    RESUME_VERDICTS,
    Landing,
    land,
    out_of_time,
)
from dev.fanout_lib import operator_hold, operator_waits, own_surface
from dev.fanout_lib.review.review_prompts import ci_fix_prompt
from dev.fanout_lib.review.review_record import Phase, Record
from dev.fanout_lib.brief import lands

TAIL_LINES = 40
# The cap on one failed job's log in the resume prompt.
LOG_CHARS = 4000
MAX_FAILING = 8
# GitHub registers a run within seconds, so two minutes means a stuck queue.
RERUN_WAIT_S = 120
RERUN_POLL_S = 10
JOB_ID = re.compile(r"/job/(\d+)")


@dataclass
class Failure:
    """One failed check: its name and the end of its job's log."""

    name: str
    tail: str = ""


def _tail(text: str) -> str:
    return "\n".join(text.strip().splitlines()[-TAIL_LINES:])[-LOG_CHARS:]


def failing_checks(run: Runner, pr: str, repo: str) -> list[Failure]:
    """The PR head's failed checks with each job's log tail; empty when the read fails."""
    # Imported here because `clean-one` imports this module from a `scripts/` snapshot that holds no
    # `hosts/lib`.
    from lib import host_modules
    from ci_verdict import RunState, parse_rollup

    out = run(["gh", "pr", "view", pr, "-R", repo, "--json", "statusCheckRollup"], None)
    try:
        checks = parse_rollup(json.loads(out.stdout)["statusCheckRollup"])
    except ValueError, KeyError, TypeError:
        return []
    failures = []
    for check in checks:
        if check.state is not RunState.FAIL:
            continue
        name = check.name or "unnamed"
        job = JOB_ID.search(check.url)
        tail = ""
        if job:
            log = run(
                [
                    "gh",
                    "run",
                    "view",
                    "--job",
                    job.group(1),
                    "-R",
                    repo,
                    "--log-failed",
                ],
                None,
            )
            tail = _tail(log.stdout)
        failures.append(Failure(name, tail))
    return failures[:MAX_FAILING]


def pr_head(run: Runner, pr: str, repo: str) -> str:
    """The PR's head commit, "" when the read fails."""
    out = run(["gh", "pr", "view", pr, "-R", repo, "--json", "headRefOid"], None)
    try:
        return str(json.loads(out.stdout).get("headRefOid") or "")
    except ValueError, AttributeError:
        return ""


def rerun_failed(
    run: Runner,
    repo: str,
    sha: str,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> bool:
    """Re-run the failed jobs of the failed `ci.yml` run on `sha`, and wait for the new attempt.

    Returns True once GitHub reports the run's next attempt. Returns False when no failed run
    is on `sha`, when `gh run rerun` fails, or when no new attempt registers within
    `RERUN_WAIT_S`. Until it registers, the head still carries the failed check runs, and a
    landing started then would read the old failure.
    """
    out = run(
        [
            "gh",
            "api",
            f"repos/{repo}/actions/workflows/ci.yml/runs"
            f"?head_sha={sha}&event=pull_request&status=failure",
            "--jq",
            "[.workflow_runs[] | [.id, .run_attempt]]",
        ],
        None,
    )
    try:
        found = json.loads(out.stdout) if out.returncode == 0 else []
    except ValueError:
        return False
    runs = [
        (r[0], r[1])
        for r in (found if isinstance(found, list) else [])
        if isinstance(r, list) and len(r) == 2 and all(isinstance(x, int) for x in r)
    ]
    if not runs:
        return False
    run_id, attempt = max(runs)
    rerun = run(["gh", "run", "rerun", str(run_id), "--failed", "-R", repo], None)
    if rerun.returncode != 0:
        return False
    end = clock() + RERUN_WAIT_S
    while clock() < end:
        now = run(
            [
                "gh",
                "api",
                f"repos/{repo}/actions/runs/{run_id}",
                "--jq",
                ".run_attempt",
            ],
            None,
        )
        if now.returncode == 0 and now.stdout.strip().isdigit():
            if int(now.stdout) > attempt:
                return True
        sleep(RERUN_POLL_S)
    return False


def lands_by_rule(pipe: BatchRun) -> bool:
    """Whether `own_surface.pr_problems` decides the landing: this repo's batch `lands` leaves."""
    target = pipe.target
    return target.is_server and not lands(pipe.host, target.repo, target.account)


def pipeline_lands(pipe: BatchRun, head: str) -> bool:
    """Whether the pipeline lands the batch's draft at `head`, recording why when not.

    A batch `brief.lands` names lands whatever its PR changes, and another repo's batch never
    lands here. Any other lands only a PR `own_surface.pr_problems` passes, still at `head`
    (option B in `docs/deploy/ci/ci-throughput.md`).
    """
    if not lands_by_rule(pipe):
        return pipe.target.is_server
    record = pipe.record
    out = pipe.run(
        ["gh", "pr", "view", record.pr, "-R", pipe.target.repo, "--json",
         own_surface.PR_FIELDS],
        None,
    )  # fmt: skip
    try:
        pr = json.loads(out.stdout)
    except ValueError:
        pr = None
    asks = operator_hold.hold("", record.operator_ask)
    if not isinstance(pr, dict):
        record.land_hold = operator_hold.first(asks, "the PR could not be read")
    elif str(pr.get("headRefOid") or "") != head:
        moved = f"the head moved from {head[:8]}"
        record.land_hold = operator_hold.first(asks, moved)
    else:
        record.land_hold = own_surface.pr_problems(
            pr, pipe.batch, own_surface.live_testpaths_only, record.operator_ask
        )
    return not record.land_hold


def ci_fix(pipe: BatchRun, line: str, failures: list[Failure]) -> Phase:
    """Resume the implementer for a red run, and re-run the failed jobs if it pushed nothing."""
    record, repo = pipe.record, pipe.target.repo
    record.ci_resumed = True
    before = pr_head(pipe.run, record.pr, repo)
    fix = pipe._claude(
        "ci-fix",
        pipe._resume(),
        ci_fix_prompt(record.pr, line, [(f.name, f.tail) for f in failures]),
    )
    if before and pr_head(pipe.run, record.pr, repo) == before:
        record.ci_rerun = rerun_failed(pipe.run, repo, before, pipe.clock, pipe.sleep)
        if record.ci_rerun:
            record.ci_rerun_jobs = [f.name for f in failures]
    return fix


# DECIDED: a daniel-box batch spends no CI run before its landing
# (`docs/deploy/ci/ci-throughput.md`, *Who opens a draft, and what lands it*).
# About 6.5% of first runs are red, and a draft can share a landing batch's run.
def land_draft(pipe: BatchRun) -> tuple[Landing, dict | None]:
    """Land the PR the pipeline left a draft, resuming the implementer once on a red run.

    A landing that ends `pr-ci-red` resumes the implementer (`ci_fix`), and the PR is landed
    once more if `LAND_MARGIN_S` of run time is left.

    Every landing first asks `operator_held`, so a PR waiting on an operator ruling is not
    landed, and the landing it returns then ran nothing.

    Returns the landing that ended last, and a `needs input:` report when the PR waits on
    an operator ruling, its CI is red with no resume left, or the resume left too little
    time to land; else None.
    """
    record, repo = pipe.record, pipe.target.repo
    pr = record.pr.rstrip("/").rsplit("/", 1)[-1]

    def landed() -> Landing:
        return land(
            pipe.run,
            pipe.worktree,
            record.pr,
            pipe.time_left,
            pipe.target.base,
            pipe.sleep,
        )

    held = operator_held(pipe)
    if held:
        return Landing(0), held
    landing = landed()
    # `conflict_resume` lands a second time, with the one resume for a red run spent.
    if landing.verdict != PR_CI_RED or record.ci_resumed or not pipe.session:
        return landing, None
    # DECIDED: the CI resume inside a running batch gets no delta review. It repairs a check CI
    # named, and the next CI run is the independent verdict on it. `ci_resume` reviews a fix pushed
    # after the batch ended.
    ci_fix(pipe, landing.line, failing_checks(pipe.run, pr, repo))
    if pipe.time_left() < LAND_MARGIN_S:
        return landing, out_of_time(record.pr)
    fixed = pr_head(pipe.run, record.pr, repo)
    if not pipeline_lands(pipe, fixed):
        why = f"the CI fix left the PR for a person: {record.land_hold}"
        return landing, needs_input(record, why)
    held = operator_held(pipe)
    if held:
        return landing, held
    landing = landed()
    again = " after one resume"
    if record.ci_rerun:
        again += " and a re-run of the failed jobs"
    if landing.verdict == PR_CI_RED:
        failures = failing_checks(pipe.run, pr, repo)
        names = ", ".join(f.name for f in failures) or "an unnamed check"
        record.ci_gate = f"failed{again}: {names}"
        why = f"CI is red{again}, so the PR needs a hand: {names}"
        return landing, needs_input(record, why)
    if landing.verdict in FINISHED_VERDICTS | RESUME_VERDICTS:
        record.ci_gate = f"passed{again}"
    else:
        record.ci_gate = f"no verdict{again}: {landing.line or f'exit {landing.rc}'}"
    return landing, None


OPERATOR_ASK = "operator ruling asked, so the pipeline did not land the PR"


def operator_held(pipe: BatchRun) -> dict | None:
    """A `needs input:` report when `operator_hold.hold` holds the PR, else None.

    It reads the PR body at the moment of the landing, so a body edited after the review
    counts, and sets `record.land_hold` to the reason. A failed read holds the PR.
    """
    record = pipe.record
    why = operator_hold.hold(pr_body(pipe), record.operator_ask)
    if not why:
        return None
    record.land_hold = why
    return needs_input(record, f"{OPERATOR_ASK}: {why}")


def left_to_a_person(pipe: BatchRun, why: str, step: str) -> dict:
    """The `needs input:` report for a PR whose head no review vouches for.

    It sets `record.land_hold`. An open operator question leads, and the report then names no
    landing command. A PR body that could not be read may hold such a question, so that report
    names none either.

    Args:
        pipe: the batch.
        why: what keeps the pipeline from landing the PR.
        step: the sentence, without its full stop, that says what comes before the landing.
    """
    record = pipe.record
    asks = operator_hold.hold(pr_body(pipe), record.operator_ask)
    hold = record.land_hold = operator_hold.first(asks, why)
    if operator_waits.reason_of(hold) == "operator-step":
        # The hold comes last, because `status_view.one_line` cuts what follows the question.
        text = (
            "pass its operator step to the operator before anyone lands it. "
            f"{step}. The hold: {hold}"
        )
    elif asks == operator_hold.UNREAD:
        text = f"{hold}. {step}. {asks}, so check it for an operator step before anyone lands it"
    elif pipe.target.is_server:
        number = record.pr.rstrip("/").rsplit("/", 1)[-1]
        text = f"{hold}. {step}, then land it: `{reland_command(number)}`"
    else:
        text = f"{hold}. {step} before you land it"
    return needs_input(record, text)


def needs_input(record: Record, why: str) -> dict:
    """The `needs input:` report that ends the batch on `why`, naming its PR."""
    # `status` reads any `https://…/pull/N` as `done`, so the hold names the PR without its scheme.
    pr = record.pr.removeprefix("https://")
    return {"type": "result", "is_error": False, "result": f"needs input: {why}.\n{pr}"}
