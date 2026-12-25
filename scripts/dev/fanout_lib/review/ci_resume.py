"""The review pipeline's answer to a landing that ended `pr-ci-red` after the batch had ended.

WHY. A PR the pipeline did not land is landed by hand after its unit has stopped. When that
landing ends `pr-ci-red`, no unit is left to resume, and a coordinator's session may not push
to the batch's branch. `fanout.py place resume` starts a unit that runs `Pipeline.run_resume`,
which calls `repair` with that landing's `VERDICT:` line.

THE RESUME. The implementer is resumed once, as the `ci-fix` phase `review_ci` runs, with
each failed check's name and log tail. A resume that pushes nothing re-runs the failed jobs
once, as it does there. A head that CI no longer reads as red, because a later run passed, is
landed again with no resume.

DECIDED: a CI fix pushed after the batch ended gets a delta review before it lands.
The in-pipeline resume (`review_ci.ci_gate`) skips one because the next CI run judges the
fix. Here the batch has ended and nobody watches the fix land, and a fix that makes a check
pass by weakening a test is green in CI. A fresh reviewer reads the fix as the
`review-ci-fix` phase, told that CI judges the failed checks, and a confident finding of
medium severity or worse holds the PR, as one left after the fix round does. A commit pushed
since the last review is read the same way when no fix was asked for, because a green check
says nothing about whether anyone read it. A PR head that cannot be read or fetched holds the
PR too.

THE RANGE. The review starts at `record.head`, the head the last review read, so it covers
every commit pushed since. A landing can have merged master into the branch since then
(`stale_base.update_branch`), so the range leaves out master's own commits
(`review_prompts.unread_range`). A head that holds `record.head` and nothing else in that
range needs no review. A head with nothing in the range that no longer holds `record.head`
lost a reviewed commit, which holds the PR.

A HELD FIX STAYS PUSHED. So does the fix of a unit killed before its review ended, so
`repair` saves a record that holds the PR before it resumes the implementer. `run_resume`
therefore runs nothing for a PR the last record's review held, until a person has started a
landing. A second resume would otherwise land the fix unread once its CI is green.

THE BOUND. One resume, and only with `LAND_MARGIN_S` of run time left, checked before the
resume and again before the re-land. A second `pr-ci-red` ends `needs input:` with the
failed checks named.
"""

from functools import partial


from dev.fanout_lib.brief import lands
from dev.fanout_lib.review.batch_run import BatchRun
from dev.fanout_lib.review.delta_confirm import split_confirmed
from dev.fanout_lib.review.review_ci import (
    ci_fix,
    failing_checks,
    land_draft,
    left_to_a_person,
    pr_head,
    server_lands,
)
from dev.fanout_lib.review.review_land import (
    LAND_MARGIN_S,
    PR_CI_RED,
    Landing,
    left_reviewed,
    out_of_time,
)
from dev.fanout_lib.review.review_prompts import (
    ci_fix_review_prompt,
    unread_range,
)
from dev.fanout_lib.review.review_record import (
    actionable,
    findings_of,
    held_for_findings,
    issues_section,
)


def _needs_input(pr: str, why: str) -> dict:
    return {"type": "result", "is_error": False, "result": f"needs input: {why}.\n{pr}"}


def _unread(pipe: BatchRun, checks: list[str], why: str, step: str) -> dict:
    """The `needs input:` report for commits no review read, which the record then holds."""
    pipe.record.review_error = f"{'CI fix' if checks else 'delta'} review: {why}"
    return left_to_a_person(pipe, why, step)


def _review(
    pipe: BatchRun, line: str, checks: list[str], before: str, after: str
) -> dict | None:
    """Have a fresh reviewer read what `after` holds past `before`, the head last read.

    Returns a `needs input:` report if the PR is held. `record.head` moves to `after` when a
    review read the range, and when the range holds nothing to read.
    """
    record = pipe.record
    number = record.pr.rstrip("/").rsplit("/", 1)[-1]
    branch = pipe.target.base.split("/", 1)[1]
    what = "the CI fix" if checks else "the commits pushed since the last review"
    after_it = f"A person must review the PR's commits after {before[:8]}"
    # The worktree lacks a head pushed from elsewhere, and a finding there would read as unverified.
    fetched = pipe.run(
        ["git", "-C", str(pipe.worktree), "fetch", "--quiet", "origin", branch,
         f"refs/pull/{number}/head"],
        None,
    )  # fmt: skip
    if fetched.returncode != 0:
        when = " after the CI fix" if checks else ""
        why = f"the PR's head could not be fetched{when}, so no review read it"
        return _unread(pipe, checks, why, after_it)
    pipe.range_base = pipe._git("merge-base", after, pipe.target.base)
    unread = pipe.run(
        ["git", "-C", str(pipe.worktree), "log", "--format=",
         *unread_range(pipe.range_base, before, after)],
        None,
    )  # fmt: skip
    if unread.returncode != 0:
        why = f"git could not read {before[:8]}..{after[:8]}, so no review read it"
        return _unread(pipe, checks, why, after_it)
    if not unread.stdout.strip():
        kept = pipe.run(
            ["git", "-C", str(pipe.worktree), "merge-base", "--is-ancestor", before, after],
            None,
        )  # fmt: skip
        if kept.returncode != 0:
            why = (
                f"the PR's head {after[:8]} no longer holds the reviewed head "
                f"{before[:8]}, so no review read it"
            )
            step = f"A person must review the PR's diff at head {after[:8]}"
            return _unread(pipe, checks, why, step)
        record.head = after
        return None
    delta = pipe._claude(
        "review-ci-fix",
        pipe._reviewer(),
        ci_fix_review_prompt(
            issues_section(pipe.brief), pipe.range_base, before, after, line, checks
        ),
    )
    left, error = findings_of(delta, record)
    if left is None:
        why = f"the review of {what} did not complete ({error})"
        step = f"A person must review the PR's commits in {before[:8]}..{after[:8]}"
        return _unread(pipe, checks, why, step)
    confirmed, unverified = split_confirmed(
        actionable(left), partial(pipe._read_at, after)
    )
    record.remaining += confirmed
    record.unverified += unverified
    record.head = after
    return held_for_findings(record, pipe.state_dir, what)


def repair(pipe: BatchRun, landing: Landing) -> tuple[Landing, dict | None]:
    """Resume the implementer once for the red CI `landing` ended on, review, and land again.

    The review reads whatever the PR's head holds that the last review did not, whether or
    not there was a red check to resume for.

    `pipe.record` names the PR and the head the last review read, and `pipe.session` the
    implementer's session.

    Returns the landing that ended last, and the `needs input:` report that ends the batch
    when one does; else None.
    """
    record, repo = pipe.record, pipe.target.repo
    number = record.pr.rstrip("/").rsplit("/", 1)[-1]
    failures = failing_checks(pipe.run, number, repo)
    checks = [f.name for f in failures]
    before = record.head
    if failures:
        if not pipe.session:
            why = (
                f"its CI is red ({', '.join(checks)}), and no session is left to resume"
            )
            return landing, _needs_input(record.pr, why)
        if pipe.time_left() < LAND_MARGIN_S:
            return landing, out_of_time(record.pr)
        pipe.save_unreviewed("the CI fix")
        ci_fix(pipe, landing.line, failures)
    head = pr_head(pipe.run, record.pr, repo)
    if not head:
        when = " after the CI fix" if checks else ""
        why = f"the PR's head could not be read{when}, so no review read it"
        step = f"A person must review the PR's commits after {before[:8]}"
        return landing, _unread(pipe, checks, why, step)
    if head != before:
        held = _review(pipe, landing.line, checks, before, head)
        if held:
            return landing, held
    if not lands(pipe.host, repo) and not server_lands(pipe, head):
        fixed = "CI fix" if checks else "branch"
        return landing, left_reviewed(record.pr, fixed, head, record.land_hold)
    if pipe.time_left() < LAND_MARGIN_S:
        return landing, out_of_time(record.pr)
    record.ci_resumed = True
    landing, stopped = land_draft(pipe)
    if not stopped and landing.verdict == PR_CI_RED:
        names = ", ".join(f.name for f in failing_checks(pipe.run, number, repo))
        why = f"CI is red again after the one resume for it: {names or 'an unnamed check'}"
        return landing, _needs_input(record.pr, why)
    return landing, stopped
