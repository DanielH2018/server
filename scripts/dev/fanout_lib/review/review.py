"""The review pipeline a `launch --review` batch runs in place of a single `claude -p`.

WHY. Without this module a fan-out batch implements, tests, opens its PR and lands it in one
context, and no other context reads the change (`docs/claude/review/failure-classes.md` class 1, "Findings get an
adversarial pass; fixes get none"). This module puts a separate review between the PR and the
landing. The lint and test checks that finish in seconds stay with the implementer; only the
slow model review moves here.

THE PHASES, each one `claude -p` in the batch's worktree:

1. implement — the brief on stdin. A `--review` brief stops the agent at its PR, a draft here.
2. review — a fresh session with the issue text and the diff only, never the implementer's
   transcript. Edit and Write are denied to it, and it returns findings as structured output.
   Before it, this repo's batch runs `base_check`, and the reviewer is told which of the PR's
   new tests pass with its code changes taken out. When this review or a delta review does
   not complete, the batch ends `needs input:` on every host and lands nothing
   (`Pipeline._unreviewed`). The PR stays a draft with no CI until a person has read the
   diff and runs `land.sh`. `run_resume` runs nothing until that landing has run. A unit
   killed before its review ended leaves the same hold: `BatchRun.save_unreviewed`
   records it before each step that leaves commits for a reviewer to read.
3. fix — only when a finding passes `actionable`; `fix_round` runs it. It resumes the
   implementer session.
4. delta review — a fresh reviewer reads the fix's commits inside the whole change. A finding
   it reports is left only if it quotes a line the fix head's file has (`delta_confirm`);
   the rest are carried unverified and hold nothing. A finding of medium severity or
   worse left by it earns one more fix and delta review, and no more.
4a. body — on every host, `body_refs` reads the PR body for a closing keyword that is not a
   `Closes #N` line, which `land.sh` refuses. One that has one resumes the implementer once, as
   the `body-fix` phase, to rewrite it. A body still carrying one when read again ends the batch
   `needs input:`, and nothing lands it.
4b. pushed — for a batch that lands here, and for another repo's batch, the PR's head must be
   the head the last review read. A fix whose push was refused leaves the PR behind it, and
   that batch ends `needs input:` naming both heads. `server_lands` makes the same comparison
   for this repo's batch on a host that does not land. While the PR waits on an operator
   ruling, this line and the one for a failed review name that step and no `land.sh`
   command.
4c. ready — on a host that does not land, `review_ci.ready_gate` marks a draft PR ready and
   waits for its CI run. A PR held for a person (`Record.person_lands`) stays a draft, and
   that person's `land.sh` marks it ready at its turn.
5. land — on the deploy host, the pipeline lands the PR as the draft it is
   (`review_ci.land_draft`, which runs `land.sh` through `review_land`). A PR that waits on
   an operator ruling (`operator_hold.hold`) is not landed, and the batch ends
   `needs input: operator ruling asked`. The landing marks it
   ready or tests it in a landing batch, so its first CI run is the one it merges on. A landing
   that ends `pr-ci-red` resumes the implementer once, as the `ci-fix` phase, and the PR is
   landed again. A landing that ends `merge-conflict` resumes it once as the `conflict`
   phase, a fresh reviewer reads the resolution, and the PR is landed again
   (`conflict_resume`). `run_resume` runs one of those two steps alone, for a landing run
   after the batch had ended; there a fresh reviewer reads a CI fix too, and any other
   commit the last review did not (`ci_resume`). The implementer is resumed as the `apply` phase only for a
   verdict that needs a decision. Before the landing, and on every other host instead of it, the
   pipeline files what is left with `findings.py open` (`leftovers`), with no session.
5b. CI wait — on a host that does not land, for this repo's batch only, `review_ci`
   waits for the PR's CI with `cc-wait gh-ci --pr` before the comment and before the leftovers
   are filed. A red verdict resumes the implementer once, as the `ci-fix` phase, with each failed
   check's name and log tail, and the wait runs again on the new head. A resume that pushed
   nothing re-runs the failed jobs once before that wait. A batch still red, or given no
   verdict within `review_ci.CI_WAIT_S` (`CI_WAIT_MAX_S` while its checks are still running),
   ends `needs input:` and nothing lands it. A
   `cancelled` run is no verdict and is waited on again. The result goes in the record as
   `ci_gate` and on the PR comment.

DECIDED: the fix round resumes the implementer session rather than starting a fresh one. The
implementer already holds the change's context, and the delta review is the independent check
on the fix. A fresh fixer would re-read the whole change for no extra separation.

THE STOP HOOK. `.claude/hooks/fanout-stop.py` fires in every session under the worktree. The
pipeline writes the running phase to `.fanout/phase` and resets the hook's block counter before
each call. The hook never blocks a `review` phase, whose final message is JSON. Every other
phase owes a PR URL; the landing's `VERDICT:` line is in its log, which the pipeline wrote.

WHAT THE IMPLEMENTER CAN WRITE. The worktree, and for another repo's batch the `.fanout/server`
snapshot this module runs from. The pipeline therefore reads the review prompt, the headless
system prompt, this repo's `.claude/settings.json` and every hook once, at start.
Each phase gets the prompts as text and runs the Stop hook from a copy outside
the worktree that is rewritten before every call. In this repo's batch, every phase after the
implementer also loads no settings file from the worktree, and the reviewer gets the start-time
`CLAUDE.md` as text; `held_hooks` says why. The pipeline kills whatever a test run it
starts leaves running (`processes.reaping`).

DISCLOSURE. The repo is public. A finding in category `security` reaches the PR comment as a
count only, is never filed with `findings.py open`, and is kept in full only in the local
record under `STATE_DIR`.

The local record also carries each phase's cost and the finding counts, and it outlives the
worktree that `clean` removes. `scripts/dev/fanout.py stats` sums the records.
"""

import json

from deploy_tools.land_lib.detach import batch_log_dir
from dev.fanout_lib.batch_state import RAN_NOTHING
from dev.fanout_lib.branch_pr import OwnPr, needs_input_report, worktree_own_pr
from dev.fanout_lib.brief import lands
from dev.fanout_lib.review.batch_run import BatchRun, drops_hooks
from dev.fanout_lib.review.review_prompts import (
    apply_prompt,
    review_prompt,
)
from dev.fanout_lib.review.fix_round import fix_rounds
from dev.fanout_lib.review.leftovers import file_leftovers
from dev.fanout_lib.review.base_check import BaseCheck
from dev.fanout_lib.review.body_refs import stray_refs_hold
from dev.fanout_lib.review.processes import reaping
from dev.fanout_lib.review.review_ci import (
    awaits_ci,
    ci_gate,
    left_to_a_person,
    needs_input,
    operator_held,
    pr_head,
    ready_gate,
    server_lands,
)
from dev.fanout_lib.land_result import last_verdict
from dev.fanout_lib.review.ci_resume import repair
from dev.fanout_lib.review.conflict_resume import land_resolving, resolve
from dev.fanout_lib.review.review_land import (
    LAND_MARGIN_S,
    MERGE_CONFLICT,
    PR_CI_RED,
    Landing,
    out_of_time,
    release,
)
from dev.fanout_lib.review.review_land import report as landing_report
from dev.fanout_lib.review.review_record import (
    Phase,
    actionable,
    comment_body,
    findings_of,
    held_for_findings,
    is_held,
    issues_section,
    last_review,
)


class Pipeline(BatchRun):
    """One batch's phases, run in order against one worktree; `BatchRun` takes its arguments."""

    def _unproven(self, base: str, head: str) -> list[str]:
        """Record which of the PR's new tests pass without its code changes, and name them.

        Every batch of this repo runs it. Another repo's batch runs none, because the check
        runs this repo's pytest configuration. It only records, so any exception it raises
        lands in `base_error` and the batch goes on to its review.
        """
        if not self.target.is_server:
            return []
        try:
            # It runs whole every test file that holds a new test, which the implementer wrote.
            with reaping():
                check = self.base_check(self.run, self.worktree, base, head)
        # A measure never stops the batch, so this catches what the check did not expect.
        except Exception as exc:
            check = BaseCheck(error=f"{type(exc).__name__}: {exc}")
        self.record.base_tests = check.new
        self.record.base_passing = check.passing
        self.record.base_error = check.error
        return check.passing

    @drops_hooks
    def run_all(self) -> dict:
        """Run every phase and return the report the unit writes to `report.json`.

        That report is the last phase's, so `status` reads it exactly as it reads a
        single-session batch: a PR URL, a `VERDICT:` line, or a blocker line.
        """
        issues = issues_section(self.brief)
        impl = self._claude("implement", self._implementer(), self.brief)
        found = OwnPr()
        if not impl.failed:
            found = worktree_own_pr(
                impl.text, self.worktree, self.target.repo, self.run
            )
        # A text naming only another PR is a defect: end here naming both.
        report = needs_input_report(found.problem) if found.problem else impl.report
        if impl.failed or not found.url:
            # Saved all the same: a batch that never reached a PR is the failure rate the records
            # measure.
            self.record.settle(report, has_pr=False)
            self.save()
            return report
        self.record.pr = found.url
        self.session = str(impl.report.get("session_id") or "")
        base = self.range_base = self._git("merge-base", "HEAD", self.target.base)
        head = self.record.head = self._git("rev-parse", "HEAD")

        # Before the base check, whose test runs can exhaust the unit's memory.
        self.save_unreviewed("the PR")
        passing = self._unproven(base, head)
        review = self._claude(
            "review", self._reviewer(), review_prompt(issues, base, head, passing)
        )
        found, error = findings_of(review, self.record)
        self.record.review_error = error
        self.record.findings = found or []
        self.record.actionable = actionable(self.record.findings)
        # What is left if no fix round runs, as when no session can be resumed.
        self.record.remaining = list(self.record.actionable)
        last = impl
        if self.record.actionable and self.session:
            last = fix_rounds(self, issues, base, head, last)

        fixed = (
            "the fix round"
            if self.record.fix_rounds
            else "a review whose fix round had no session"
        )
        # First, because a failed delta review leaves findings nobody judged, and
        # `held_for_findings` lets the ready gate spend a CI run.
        held = (
            self._unreviewed()
            or held_for_findings(self.record, self.state_dir, fixed)
            or self._body_held()
            or self._unpushed()
        )
        # A kill in the CI wait or the landing leaves the review's own result on record.
        self.save()
        # A PR this pipeline or a person lands stays a draft, since `land.sh` gives it its one CI
        # run. Any other is marked ready, since a draft gets no CI.
        lands_it = held is None and (
            lands(self.host, self.target.repo) or server_lands(self, self.record.head)
        )
        waits = not lands_it and not self.record.person_lands
        ready = ready_gate(self) if waits else None
        final = held or ready
        if final is None and waits and awaits_ci(self.host, self.target):
            # Before the comment, so the comment carries the CI gate beside the others.
            last, final = ci_gate(self, last)
        # Before the comment, so the comment names the hold `land_draft` would refuse on.
        operator = operator_held(self) if lands_it else None
        comment = ["gh", "pr", "comment", self.record.pr, "--body-file", "-"]
        self.run(comment, comment_body(self.record))
        final = final or self._finish(last, lands_it, operator)
        self.record.settle(final, has_pr=True)
        self.save()
        held = sum(1 for f in self.record.remaining if is_held(f))
        if held:
            final = dict(final)
            final["result"] = (
                f"{held} unresolved security findings are held off the public tracker; "
                f"read them in {self.state_dir}.\n{final.get('result') or ''}"
            )
        return final

    def _body_held(self) -> dict | None:
        """A `needs input:` report when the PR body keeps a closing keyword `land.sh` refuses."""
        why = stray_refs_hold(self)
        if not why:
            return None
        self.record.land_hold = why
        return needs_input(self.record, why)

    def _unreviewed(self) -> dict | None:
        """A `needs input:` report when a review of the PR did not complete."""
        record = self.record
        if not record.review_error:
            return None
        why = f"the review did not complete ({record.review_error})"
        step = f"A person must review the diff at head {record.head[:8]}"
        # The final report counts the security findings, which the comment does not list.
        unjudged = sum(1 for f in record.remaining if not is_held(f))
        if unjudged:
            step = (
                f"{step} and its unjudged findings ({unjudged}, in the review comment)"
            )
        behind = self._behind()
        if behind:
            why = f"{why}, and {behind}"
            step = f"{self._push_step()}. {step}"
        return left_to_a_person(self, why, step)

    def _unpushed(self) -> dict | None:
        """A `needs input:` report when the PR's head is not the head the last review read."""
        # `server_lands` compares the two heads for these batches.
        if awaits_ci(self.host, self.target):
            return None
        behind = self._behind()
        return left_to_a_person(self, behind, self._push_step()) if behind else None

    def _behind(self) -> str:
        """How the PR's head differs from the batch's own, "" when it does not."""
        head = pr_head(self.run, self.record.pr, self.target.repo)
        if not head:
            return "the PR's head could not be read"
        own = self.record.head
        return "" if head == own else f"the PR's head is at {head[:8]}, not {own[:8]}"

    def _push_step(self) -> str:
        return f"Push {self.worktree} to the PR's branch"

    def _finish(self, last: Phase, lands_it: bool, operator: dict | None) -> dict:
        if operator or not lands_it:
            file_leftovers(self)
            return operator or last.report
        if self.time_left() < LAND_MARGIN_S:
            return out_of_time(self.record.pr)
        # Filed before the merge, so the PR body names each leftover's issue.
        file_leftovers(self)
        return self._landed(*land_resolving(self))

    def _landed(self, landing: Landing, stopped: dict | None) -> dict:
        """The batch's final report after its last landing, resuming for a verdict that needs it."""
        self.record.verdict = landing.line or f"none (exit {landing.rc})"
        try:
            if stopped:
                return stopped
            if landing.resumes and self.session:
                log_dir = str(batch_log_dir(self.worktree))
                prompt = apply_prompt(self.record.pr, landing, log_dir)
                return self._claude("apply", self._resume(), prompt).report
            return landing_report(self.record.pr, landing)
        finally:
            release(self.run, self.worktree, landing)

    @drops_hooks
    def run_resume(self, pr: str, line: str, landed: str) -> dict:
        """Repair what a landing run after the batch ended stopped on, then land again.

        `fanout.py place resume` starts the unit that calls this in place of `run_all`. A
        `pr-ci-red` line runs `ci_resume.repair`, and any other line, a `merge-conflict` one
        included, runs `conflict_resume.resolve`. Nothing runs before it: the implementer's
        session is the one the first run left in `.fanout/implement.json`, and the reviewed
        head is the one the batch's newest record names. When no record names one, or git
        cannot read it, the PR is left to a person and nothing runs or is saved. That
        record's `operator_ask` carries over, so the landing still holds for it.

        A PR that record's review held is not resumed until a landing newer than the record
        has run, because only a person starts one. Until then this returns the record's
        hold and saves nothing, so the record goes on holding the PR.

        Args:
            pr: the batch's PR URL.
            line: the `VERDICT:` line of the landing that stopped.
            landed: that landing's `resume.LandingLog.stamp`, "" when no landing has run or
                its log holds no time.

        Returns:
            The report the unit writes to `report.json`, as `run_all` returns it.
        """
        record = self.record
        record.resumed = True
        record.pr = pr
        reviewed = last_review(self.state_dir, self.batch)
        if reviewed.held and not reviewed.landed_since(landed):
            why = "The resume ran nothing, because " + (
                "no landing is newer than this hold"
                if landed
                else "no landing's time was found to compare with this hold; if a person has "
                "landed the PR since, rename that landing's log to "
                "`land<pr>-<UTC start as YYYYMMDD-HHMMSS>.log` and name it with --log"
            )
            report = needs_input(record, f"{reviewed.held} {why}")
            return {**report, RAN_NOTHING: True}
        try:
            first = json.loads(
                (self.worktree / ".fanout" / "implement.json").read_text()
            )
        except OSError, ValueError:
            first = {}
        self.session = (
            str(first.get("session_id") or "") if isinstance(first, dict) else ""
        )
        record.head = reviewed.head
        record.operator_ask = reviewed.operator_ask
        self.range_base = (
            self._git("merge-base", record.head, self.target.base)
            if record.head
            else ""
        )
        if not self.range_base:
            unread = (
                f"git has no merge base for it ({record.head[:8]})"
                if record.head
                else f"no record of batch {self.batch} names one"
            )
            why = (
                "the head the last review read could not be read, because "
                f"{unread}, so the resume ran nothing"
            )
            report = left_to_a_person(self, why, "A person must review the PR's diff")
            return {**report, RAN_NOTHING: True}
        verdict = last_verdict(line)[0]
        if verdict == PR_CI_RED:
            ended = repair(self, Landing(1, PR_CI_RED, line))
        else:
            ended = resolve(self, Landing(1, MERGE_CONFLICT, line))
        final = self._landed(*ended)
        record.settle(final, has_pr=True)
        self.save()
        return final
