"""The words a landing ends with: the verdict set, the cause set, the Outcome, and say().

An Outcome is raised by `Landing.die` and `Landing.finish` and returned by `pipeline.run`.
It carries verdict and exit code together, so neither can be printed without the other --
land.sh assigned LAND_VERDICT on the line before each `exit`, and a test grepped that they
were adjacent.

BOTH VOCABULARIES ARE CLOSED, AND BOTH ARE READ BY THE LANDINGS BOARD. `Verdict` is what the
`VERDICT:` line prints; `Cause` is the one-token reason beside a `deploy-failed` verdict in
the logfmt annotation, and the board groups by it. They are `StrEnum`s so pyright catches a typo
at the assignment rather than when the branch runs; the string values are unchanged, and the
runtime check in `Outcome.__init__` stays for a value that arrives from outside.
"""

import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from lib.exit_codes import LAND_FAILED, LAND_GAVE_UP


class Verdict(StrEnum):
    """How a landing ended, as printed on the `VERDICT:` line."""

    SETTLED = "settled"
    UNHEALTHY = "unhealthy"
    DEPLOY_FAILED = "deploy-failed"
    NOTHING_TO_DEPLOY = "nothing-to-deploy"
    NEEDS_MANUAL_APPLY = "needs-manual-apply"
    DEFERRED = "deferred"
    MERGE_CONFLICT = "merge-conflict"
    PR_CI_RED = "pr-ci-red"
    MERGE_TIMEOUT = "merge-timeout"
    CI_RED = "ci-red"
    CI_TIMEOUT = "ci-timeout"
    # GitHub never ran CI for the merge commit and no later master commit stands in for it. No
    # re-run converges, so this is not a resume point.
    CI_UNPROVEN = "ci-unproven"
    # The landing stopped on a refusal or an error of its own before it reached any other
    # verdict: the landing policy, a PR closed unmerged or with changes requested, a read
    # that failed. `Outcome` gives every exit-1 end this verdict when its site named none,
    # so no exit-1 landing ends without a `VERDICT:` line. The detail says which.
    REFUSED = "refused"
    HANDOFF_TIMEOUT = "handoff-timeout"
    # A host the landing waits on has no package at or after the merge and the builder reports a
    # failing reason. A re-run converges once the builder publishes.
    UNBUILT = "unbuilt"


VERDICTS = frozenset(Verdict)


class Cause(StrEnum):
    """Which end of its verdict a landing reached, for the board's `by (cause)` and `NEXT`.

    The verdict alone cannot tell a tag nothing applies from a held promotion or a failed soak,
    and each of those needs a different next action.

    PROMOTE_* NAME HOW A WAIT ON PROMOTION ENDED (`promote_lib/wait.py:land_wait`), for a PR whose tag
    Flux applies. `promote-held` is DEPLOY_HOLD holding, beside `deploy-failed`.
    `soak-failed` is R's `flux/soak` reading a `failure` that the `soak` Kustomization
    confirms, beside `deploy-failed`, read before `verify` writes the hold that would end the
    wait as `promote-held` a poll later (D5.3b3).
    `promote-timeout` is the wait reaching its deadline: twice the promote timeout, counted
    again from each poll that reads an earlier commit's verification in flight. It rides beside
    `deferred`: the promotion applies this PR itself, and a later one may still cover it.
    `promote-stopped` rides beside `deferred` when the merge's `promote` run stopped at its CI
    wait and the commit's CI has passed since, so the detail names the dispatch that promotes it
    (`stopped_promotion.py`).

    `gate-unreadable` rides beside `deferred` from step 6 for a health gate that could not grade
    a workload: it could not read its store, or its tree was older than `origin/master`, past
    every retry. Nothing gates health again after it, so `land_probe` reads it as a give-up
    rather than a plain deferral. A promotion wait that found no kubectl or no readable
    kubeconfig ends `gate-unreadable` too: nothing it waits on can be read until the host's
    setup is fixed.

    `outside-diff` rides beside `unhealthy` when every unhealthy tag is one the PR's diff did not
    reach: it joined the gate as a dependent of a tag the diff changed. Its fault may be another
    PR's, or this PR's through the dependency, so the verdict stays `unhealthy`.

    `landing-live` rides beside a `refused` with exit 75 that started no landing, because
    another landing of the PR holds its lock (`pr_lock.py`). It is on the `LAND-RESULT:` line
    only: that stop writes no annotation, so the board never counts it.

    `reconcile-held` rides beside `deploy-failed` from the host wait, when a host it waits on
    reads `homelab_host_reconcile_ok` 0 with this merge installed, or by the wait's end: the
    failed reconcile holds the host until a newer version of its package reconciles, or the
    operator runs the detail's `homelab-updater --clear-hold`, which needs root.

    `updater-not-due` rides beside `deferred` from the host wait, when a host's updater timer
    is not armed, so the detail names the updater's start command. Starting it needs root.

    `own-red` rides beside `ci-red` when master CI is red on the merge commit itself and green
    on its first parent: this PR's change turned master red, and no wait clears it.

    `master-moved` rides beside a `refused` with exit 1 from a landing a fresh checkout ran
    (`fresh.CHILD_ENV`), when master moved past its landing code again before the merge. It
    also rides beside one whose green head reached the merge after master changed a path the
    PR changes (`stale_base.refuse_stale_overlap`). Nothing merged, and the same command
    re-runs from a newer checkout, or updates the branch first. A head the operator approved
    carries no cause there: it needs a new head and a new approval.

    `head-stale` rides beside that second refusal when `LAND_REQUIRE_HEAD` names the head, so
    the same command would be refused again. The caller updates the branch, checks the new head
    and re-runs with it. The unattended Renovate lander reads it
    (`hosts/components/renovate-agent/files/land_renovate_pr.py`).

    `checkout-behind` rides beside a `refused` with exit 1 from a lander unit whose checkout
    holds older landing code than master, before anything merges
    (`classify.refuse_stale_code_before_merge`). The unit cannot take `--fresh`, so the same
    command lands once `homelab-checkout-sync` has brought the checkout to the commit
    `LAND-RESULT:` names in `needs`. The
    unattended Renovate lander reads this cause too.

    `read-failed` rides beside a `refused` with exit 1 when a GitHub read or a git fetch still
    failed after its retries and nothing has merged. GitHub never answered or refused the
    caller's rate, so the PR needs no fix. A 4xx answer carries no cause.

    `needs-approval` rides beside a `refused` with exit 77 from the landing policy when the PR
    needs the operator's approval and the approver's latest review does not approve its head.
    `pr-closed` rides beside a `refused` for a PR closed without merging. Both describe the
    PR, not the pipeline.
    """

    TAG_MISS = "tag-miss"
    PROMOTE_HELD = "promote-held"
    PROMOTE_TIMEOUT = "promote-timeout"
    PROMOTE_STOPPED = "promote-stopped"
    GATE_UNREADABLE = "gate-unreadable"
    OUTSIDE_DIFF = "outside-diff"
    SOAK_FAILED = "soak-failed"
    LANDING_LIVE = "landing-live"
    RECONCILE_HELD = "reconcile-held"
    UPDATER_NOT_DUE = "updater-not-due"
    OWN_RED = "own-red"
    MASTER_MOVED = "master-moved"
    HEAD_STALE = "head-stale"
    CHECKOUT_BEHIND = "checkout-behind"
    READ_FAILED = "read-failed"
    NEEDS_APPROVAL = "needs-approval"
    PR_CLOSED = "pr-closed"
    INVALID = "invalid-cause"


CAUSES = frozenset(Cause)

# The causes whose landing's one open action is promoting a merge commit master CI passed, so a
# later promotion that covers it finishes the landing. Not `ci-red`: that commit never went green.
PROMOTION_CAUSES = frozenset(
    {Cause.PROMOTE_HELD, Cause.PROMOTE_TIMEOUT, Cause.PROMOTE_STOPPED}
)

# The causes whose landing failed its soak after its merge, so a later promotion whose soak
# passed on a master that contains the merge commit, moving `last-good` past it, settles it.
SOAK_CAUSES = frozenset({Cause.SOAK_FAILED})

# Each verdict of a landing whose tags failed their health gate, to the verdict a later landing
# ends with once the tags that failed pass it, which settles the earlier landing too.
REGRADED_BY: dict[Verdict, Verdict] = {Verdict.UNHEALTHY: Verdict.SETTLED}


class Next(StrEnum):
    """What the session that ran a landing does next, as `LAND-RESULT:`'s `next` field prints it.

    `wait:<source>` names a `cc-wait` source to wait on before re-running the same `land.sh`
    command. `follow:land` waits on another landing of the PR with `cc-wait land`, and that
    landing's result is this PR's: re-running `land.sh` would only be refused again.
    `dispatch-and-rerun` dispatches the workflow runs the detail names, then re-runs, and
    `fix-builder-and-rerun` repairs the host package builder, then re-runs. Neither changes
    the PR.
    """

    DONE = "done"
    RERUN = "rerun"
    WAIT_LANDING_CLEAR = "wait:landing-clear"
    FOLLOW_LAND = "follow:land"
    FIX_AND_RERUN = "fix-and-rerun"
    DISPATCH_AND_RERUN = "dispatch-and-rerun"
    FIX_BUILDER_AND_RERUN = "fix-builder-and-rerun"
    APPLY_BY_HAND = "apply-by-hand"
    OPERATOR = "operator"


@dataclass(frozen=True)
class Ending:
    """What a landing's state record names beside its verdict.

    Attributes:
        cause: The verdict's `Cause`, or "".
        tags: The landing's deploy tags, as `Ledger.tags_label` lists them.
        next: The landing's `Next` action, or "" for a landing that named no verdict and
            merged nothing (`Ledger.ending`).
        failed: The tags an `unhealthy` landing found unhealthy. Empty when the gate left a tag
            ungraded or named no failure, so any of `tags` may be unhealthy.
    """

    cause: str = ""
    tags: tuple[str, ...] = ()
    next: str = ""
    failed: tuple[str, ...] = ()


# Each verdict's tone (`ok`, `none`, `warn` or `bad`) and the step it asks for. The deploy UI shows
# both beside a landing (`land.sh --status`), and `step` falls back to the sentence.
HINTS: dict[Verdict, tuple[str, str]] = {
    Verdict.SETTLED: (
        "ok",
        "Deployed and settled. Run the check the verdict names after `check owed:`, or "
        "exercise the change itself: the gate sees the workload, not your change.",
    ),
    Verdict.NOTHING_TO_DEPLOY: (
        "none",
        "Nothing deployed: the PR changed no service and no host package. A PR that changes "
        "a host package waits for that host to apply it and ends settled instead. A tag the "
        "verdict calls suspended deploys nothing until a PR removes its `flux_suspend`.",
    ),
    Verdict.UNHEALTHY: (
        "bad",
        "Deployed, but a changed workload failed its health gate, and the landing's log names "
        "it. Fix it in a new PR.",
    ),
    Verdict.DEPLOY_FAILED: (
        "bad",
        "The deploy failed. Cause promote-held is the operator's DEPLOY_HOLD to clear. "
        "The verdict line names any other cause.",
    ),
    Verdict.NEEDS_MANUAL_APPLY: (
        "warn",
        "Landed but not live. Read every remediation line in the landing's log, not only the "
        "first: one PR can need two.",
    ),
    Verdict.DEFERRED: (
        "warn",
        "The landing stopped waiting. A host's updater applies its package on its own "
        "timer; for anything else, re-run land.sh to grade the deploy.",
    ),
    Verdict.MERGE_CONFLICT: (
        "bad",
        "The PR conflicts with master. Rebase, push and re-run.",
    ),
    Verdict.PR_CI_RED: (
        "bad",
        "The PR's own CI is red. `ghread run failures --pr <n>` names what failed. Fix it, "
        "push and re-run land.sh: the push alone starts no CI run.",
    ),
    Verdict.MERGE_TIMEOUT: (
        "warn",
        "The merge budget ran out. Nothing deployed; re-run the same command.",
    ),
    Verdict.CI_RED: (
        "bad",
        "Master CI is red on the merge commit. Nothing deployed; re-run land.sh when "
        "`cc-wait landing-clear` ends 0.",
    ),
    Verdict.CI_TIMEOUT: (
        "warn",
        "Master CI did not finish in time. Nothing deployed; re-run the same command.",
    ),
    Verdict.CI_UNPROVEN: (
        "bad",
        "GitHub never ran CI for the merge commit, so a re-run alone never converges. If no "
        "commit after it has run CI, run `gh workflow run ci.yml --ref master`. Once the tip "
        "is green, dispatch promote for it as the verdict says, then re-run land.sh.",
    ),
    Verdict.REFUSED: (
        "bad",
        "The landing stopped before deploying anything. The detail says why; fix that and "
        "re-run.",
    ),
    Verdict.HANDOFF_TIMEOUT: (
        "warn",
        "The landing may still be running. Re-run the same command; it waits on the "
        "lander unit again, or names the live landing.",
    ),
    Verdict.UNBUILT: (
        "bad",
        "No package of a host at or after the merge, and the builder reports why. Fix the "
        "builder (probe.py builder), then re-run.",
    ),
}

# The step an ending asks for where its verdict's `HINTS` sentence is too general, keyed as
# `NEXT` is. Every cause and exit code in `NEXT` has a row.
STEPS: dict[tuple[str, str | int | None], str] = {
    (Verdict.DEFERRED, None): (
        "A host's updater applies its package on its own timer, so there is nothing to re-run."
    ),
    (Verdict.DEFERRED, Cause.PROMOTE_TIMEOUT): (
        "No promotion covered the merge commit in time. Read the promote workflow's failed "
        "`publish` jobs first, then re-run land.sh."
    ),
    (Verdict.DEFERRED, Cause.PROMOTE_STOPPED): (
        "The commit's promotion stopped before its CI passed, and nothing starts another until "
        "the next merge. Run the promote dispatch in the verdict, then re-run land.sh."
    ),
    (Verdict.DEFERRED, Cause.GATE_UNREADABLE): (
        "The health gate could not grade a workload, and the landing's log says why. Nothing "
        "grades it later, so re-run land.sh."
    ),
    (Verdict.DEFERRED, Cause.UPDATER_NOT_DUE): (
        "The host's updater timer is not armed, and starting the updater needs root. Report "
        "the command in the verdict to the operator and stop. Re-run land.sh once it has run."
    ),
    (Verdict.UNHEALTHY, Cause.OUTSIDE_DIFF): (
        "The PR's diff reached none of the unhealthy tags. Find out whether another change or "
        "this PR's dependency broke them, then re-run land.sh once they are healthy."
    ),
    (Verdict.DEPLOY_FAILED, None): (
        "The promotion failed. Report what the verdict names to the operator and stop."
    ),
    (Verdict.DEPLOY_FAILED, Cause.TAG_MISS): (
        "No k8s entry declares a tag named on `--tags`. Correct the tag and re-run land.sh."
    ),
    (Verdict.DEPLOY_FAILED, Cause.PROMOTE_HELD): (
        "DEPLOY_HOLD holds promotion, and only the operator decides to clear it. Name the hold "
        "and stop. Re-run land.sh when `cc-wait landing-clear` ends 0."
    ),
    (Verdict.DEPLOY_FAILED, Cause.SOAK_FAILED): (
        "The soak failed on the promoted revision. Report the services that the kubectl "
        "command in the landing's log names, and stop."
    ),
    (Verdict.DEPLOY_FAILED, Cause.RECONCILE_HELD): (
        "A host's failed reconcile holds its updates. If this PR's host package is at fault, "
        "land the fix: a held host installs a newer version by itself, once per version. "
        "Otherwise report the host and its `--clear-hold` command, which needs root, and stop."
    ),
    (Verdict.CI_RED, Cause.OWN_RED): (
        "This PR turned master red, and no wait clears it. Fix master in a new PR, then re-run "
        "land.sh."
    ),
    (Verdict.REFUSED, LAND_GAVE_UP): (
        "A landing rule refused the merge, such as DEPLOY_HOLD or the reboot window. Run "
        "`cc-wait landing-clear`, then re-run land.sh. If the PR is itself the fix for the "
        "hold, the operator merges it by hand."
    ),
    (Verdict.REFUSED, Cause.LANDING_LIVE): (
        "Another landing of this PR is running. Wait on it with the `cc-wait land` command in "
        "the verdict, and start no second one."
    ),
    (Verdict.REFUSED, Cause.MASTER_MOVED): (
        "Master moved past what this landing had tested. The PR needs no fix: re-run the same "
        "command."
    ),
    (Verdict.REFUSED, Cause.CHECKOUT_BEHIND): (
        "The lander unit's checkout is older than master. The PR needs no fix: re-run once "
        "homelab-checkout-sync has brought it to the commit `needs` names."
    ),
    (Verdict.REFUSED, Cause.READ_FAILED): (
        "A GitHub read or a fetch still failed after its retries. The PR needs no fix: re-run "
        "the same command."
    ),
    (Verdict.REFUSED, Cause.NEEDS_APPROVAL): (
        "The PR's head waits for the operator's review. Report it and stop."
    ),
}

# What a change waits on after a landing that names each `next` action, in the deploy UI's words.
NEXT_LABELS: dict[Next, str] = {
    Next.DONE: "nothing: the landing is done",
    Next.RERUN: "a re-run of land.sh",
    Next.WAIT_LANDING_CLEAR: "master CI or DEPLOY_HOLD to clear, then a re-run",
    Next.FOLLOW_LAND: "the PR's other landing",
    Next.FIX_AND_RERUN: "a fix to the PR, then a re-run",
    Next.DISPATCH_AND_RERUN: "the workflow runs the verdict names, then a re-run",
    Next.FIX_BUILDER_AND_RERUN: "a fix to the host package builder, then a re-run",
    Next.APPLY_BY_HAND: "an apply by hand",
    Next.OPERATOR: "the operator",
}


# Each verdict's next action, keyed `(verdict, None)`, and the causes or exit codes that change
# it, keyed `(verdict, cause)` or `(verdict, exit code)`. The cause wins, then the exit code.
# `STEPS` says the same action in a sentence.
NEXT: dict[tuple[str, str | int | None], Next] = {
    (Verdict.SETTLED, None): Next.DONE,
    (Verdict.NOTHING_TO_DEPLOY, None): Next.DONE,
    # A host's updater applies its package; cc-wait ends it with exit 4.
    (Verdict.DEFERRED, None): Next.DONE,
    (Verdict.DEFERRED, Cause.PROMOTE_TIMEOUT): Next.FIX_AND_RERUN,
    (Verdict.DEFERRED, Cause.PROMOTE_STOPPED): Next.DISPATCH_AND_RERUN,
    (Verdict.DEFERRED, Cause.GATE_UNREADABLE): Next.RERUN,
    (Verdict.DEFERRED, Cause.UPDATER_NOT_DUE): Next.OPERATOR,
    (Verdict.UNHEALTHY, None): Next.FIX_AND_RERUN,
    # The PR needs no fix unless its own change broke the dependent.
    (Verdict.UNHEALTHY, Cause.OUTSIDE_DIFF): Next.RERUN,
    (Verdict.DEPLOY_FAILED, None): Next.OPERATOR,
    # The held host's `--clear-hold` needs sudo.
    (Verdict.DEPLOY_FAILED, Cause.RECONCILE_HELD): Next.OPERATOR,
    (Verdict.DEPLOY_FAILED, Cause.TAG_MISS): Next.FIX_AND_RERUN,
    (Verdict.DEPLOY_FAILED, Cause.PROMOTE_HELD): Next.WAIT_LANDING_CLEAR,
    (Verdict.DEPLOY_FAILED, Cause.SOAK_FAILED): Next.OPERATOR,
    (Verdict.NEEDS_MANUAL_APPLY, None): Next.APPLY_BY_HAND,
    (Verdict.MERGE_CONFLICT, None): Next.FIX_AND_RERUN,
    (Verdict.PR_CI_RED, None): Next.FIX_AND_RERUN,
    (Verdict.MERGE_TIMEOUT, None): Next.RERUN,
    (Verdict.CI_RED, None): Next.WAIT_LANDING_CLEAR,
    (Verdict.CI_RED, Cause.OWN_RED): Next.FIX_AND_RERUN,
    (Verdict.CI_TIMEOUT, None): Next.RERUN,
    (Verdict.CI_UNPROVEN, None): Next.DISPATCH_AND_RERUN,
    (Verdict.REFUSED, None): Next.FIX_AND_RERUN,
    # A landing rule refused before the merge (`slots.py`), and a re-run waits in line again.
    (Verdict.REFUSED, LAND_GAVE_UP): Next.RERUN,
    (Verdict.REFUSED, Cause.LANDING_LIVE): Next.FOLLOW_LAND,
    (Verdict.REFUSED, Cause.MASTER_MOVED): Next.RERUN,
    (Verdict.REFUSED, Cause.CHECKOUT_BEHIND): Next.RERUN,
    (Verdict.REFUSED, Cause.READ_FAILED): Next.RERUN,
    (Verdict.REFUSED, Cause.NEEDS_APPROVAL): Next.OPERATOR,
    (Verdict.HANDOFF_TIMEOUT, None): Next.RERUN,
    (Verdict.UNBUILT, None): Next.FIX_BUILDER_AND_RERUN,
}


def next_action(verdict: str | None, cause: str, rc: int) -> Next | None:
    """The `NEXT` row for a landing that ended `verdict`, beside `cause`, with exit `rc`.

    Returns None for a landing that named no verdict, such as a usage error, and `operator`
    for a verdict with no row: `result_line` runs just above the `VERDICT:` line, which a
    raise here would leave unprinted.
    """
    if verdict is None:
        return None
    return _row(NEXT, verdict, cause, rc) or Next.OPERATOR


def step(verdict: str, cause: str, rc: int) -> str:
    """The sentence that says what to do after a landing that ended `verdict`, or "" for an unknown one."""
    general = HINTS[Verdict(verdict)][1] if verdict in VERDICTS else ""
    return _row(STEPS, verdict, cause, rc) or general


def _row[T](
    table: dict[tuple[str, str | int | None], T], verdict: str, cause: str, rc: int
) -> T | None:
    """`table`'s row for an ending: the cause's, then the exit code's, then the verdict's own."""
    for key in ((verdict, cause), (verdict, rc), (verdict, None)):
        if key in table:
            return table[key]
    return None


class Outcome(Exception):
    """How a landing ends: the exit code, the verdict, and what to print.

    An exit-75 outcome must name a verdict, or the Landings board buckets it as
    `aborted` and it reads as lock contention. An exit-1 outcome that names none takes
    `refused`, so every exit-1 end prints a `VERDICT:` line too. Exit 64, a usage
    error, prints none.

    `recorded` is the detail `--verdict-file` records when it differs from the printed one,
    such as a broad landing's full tag list where the VERDICT line prints a count.

    `error` is the `land: <error>` stderr line, printed only when no VERDICT line carries it.
    "" means there is none: `Landing.finish` raises without one. It is a `str` rather than
    `str | None` so a caller that reads it needs no narrowing.

    `cause` is the `Cause` this end brings, or None to keep the one the ledger holds.
    `pipeline.run` copies it to the ledger. A phase that catches the outcome and carries on
    drops the cause with it, which a cause set on the ledger before the raise would not be.
    """

    def __init__(
        self,
        rc: int,
        detail: str,
        verdict: str | None = None,
        error: str = "",
        recorded: str = "",
        cause: Cause | None = None,
    ) -> None:
        if verdict is not None and verdict not in VERDICTS:
            raise ValueError(f"unknown verdict {verdict!r}")
        if rc == LAND_GAVE_UP and verdict is None:
            raise ValueError("an exit-75 outcome must name a verdict")
        if rc == LAND_FAILED and verdict is None:
            verdict = Verdict.REFUSED
        super().__init__(detail)
        self.rc = rc
        self.detail = detail
        self.verdict = verdict
        self.error = error
        self.recorded = recorded or detail
        self.cause = cause

    def emit(self) -> None:
        """Print `VERDICT: <verdict> (<detail>)` on stdout, else `land: <error>` on stderr.

        The VERDICT detail already carries the error, so a stop prints the sentence once.
        """
        if self.error and not self.verdict:
            print(f"land: {self.error}", file=sys.stderr)
        if self.verdict:
            print(f"VERDICT: {self.verdict} ({self.detail})")

    def add_notes(self, notes: list[str]) -> None:
        """Append `notes` to the detail, both the printed and the recorded one."""
        self.detail = "; ".join((self.detail, *notes))
        self.recorded = "; ".join((self.recorded, *notes))

    def file_line(self) -> str:
        """The result line `--verdict-file` records: the VERDICT line, or why it stopped without one."""
        if self.verdict:
            return f"VERDICT: {self.verdict} ({self.recorded})"
        return f"STOPPED: rc={self.rc} {self.recorded}"


# The machine line land.sh prints just above its `VERDICT:` line (`ledger.result_line`).
RESULT_PREFIX = "LAND-RESULT:"
# Opens a verdict file's last line, which holds the landing's `Cause`.
_CAUSE_PREFIX = "cause="
# A verdict file's whole text while its landing runs.
PENDING = "PENDING"


@dataclass(frozen=True)
class VerdictFile:
    """What `--verdict-file` holds: the result line, the `LAND-RESULT:` line, then the cause.

    A lander unit hands this file to the agent that started it, instead of the landing's whole
    output, as renovate-agent's lander does with its own verdict file. The `LAND-RESULT:` line
    rides along for the programs that read a landing's log, and the cause because the unit
    records it in the operator's verdict log, which the agent cannot read.

    Attributes:
        line: `PENDING` while the landing runs, then `Outcome.file_line`.
        cause: The landing's `Cause`, or "" for none.
        result: The `LAND-RESULT:` line the landing printed, or "" for one that printed none.
    """

    line: str
    cause: str = ""
    result: str = ""

    @classmethod
    def parse(cls, text: str) -> "VerdictFile":
        """The file's `text` read back; a line the file lacks reads as ""."""
        body, _, last = text.rstrip("\n").rpartition("\n")
        if not last.startswith(_CAUSE_PREFIX):
            return cls(text.strip())
        cause = last.removeprefix(_CAUSE_PREFIX)
        line, _, result = body.rpartition("\n")
        if result.startswith(RESULT_PREFIX):
            return cls(line.strip(), cause, result)
        return cls(body.strip(), cause)

    def write(self, path: str) -> None:
        """Replace `path` with this, whole: a reader sees the old file or the new one, never half.

        The file is UTF-8. A character UTF-8 cannot hold, such as a lone surrogate from a
        `surrogateescape`-decoded argument, is written as its `\\uXXXX` escape rather than raised.
        """
        target = Path(path)
        tmp = target.with_name(target.name + ".tmp")
        # A one-line PENDING keeps a reader that predates the cause line on its no-verdict path.
        # The cause stays last: the unit and its reader run from different checkouts.
        lines = [self.line]
        if self.line != PENDING:
            lines += [self.result] if self.result else []
            lines.append(f"{_CAUSE_PREFIX}{self.cause}")
        tmp.write_text(
            "".join(f"{each}\n" for each in lines),
            encoding="utf-8",
            errors="backslashreplace",
        )
        tmp.replace(target)


def say(text: str, at: float | None = None) -> None:
    """A two-space-indented progress line, the shape the skill quotes.

    Args:
        at: When the step it reports happened, in epoch seconds. The line then opens with
            that time in UTC, so the seconds a step of the turn took can be read off the log.
    """
    stamp = (
        "" if at is None else f"{datetime.fromtimestamp(at, UTC):%Y-%m-%dT%H:%M:%SZ} "
    )
    print(f"  {stamp}{text}")


# What a `deferred` with cause `promote-timeout` means, printed by `promotion.wait_on_promotion`.
# This deferral may not end on its own: a publish refusal leaves no `sha-<commit>` tag to
# promote. `land_probe` reads the note and reports the landing as `gave-up`, a resume point.
PROMOTE_TIMEOUT_NOTE = (
    "  No promotion covered this merge commit in time. This is NOT the ordinary deferral: a "
    "publish refusal leaves no sha-<commit> tag to promote.\n"
    "  Read the `promote` workflow's failed `publish` jobs first, then re-run land.sh."
)


# Nothing re-gates health, so this deferral never ends on its own. Recorded as
# `Cause.GATE_UNREADABLE`, reported by `land_probe` as `gave-up`, a resume point.
UNREADABLE_GATE_NOTE = (
    "  The health gate could not grade every deployed workload, and the lines above say why. "
    "This is NOT the ordinary deferral: nothing gates health again.\n"
    "  Re-run land.sh to gate again."
)


def disarmed(where: str, consequence: str) -> str:
    """The message for await_ci's CI_DISARMED, shared by ci.py's step 3 and merge.py's direct merge.

    Not a CI result: await_ci refused to report one because its required-context set is
    empty. Waiting or re-running changes nothing; re-arming the gate does.
    """
    return (
        f"the CI gate is disarmed{where} — await_ci requires no CI contexts, so it "
        f"reports no verdict; {consequence}. To re-arm it, set REQUIRED_CONTEXTS in "
        "scripts/deploy_tools/await_ci.py to ci_required_contexts in estate/vars.yml"
    )


def host_not_waited_note(targets: list) -> str:
    """The line naming each host target a landing ended without waiting on."""
    hosts = ", ".join(t.host for t in targets)
    return f"  it also changes the package of {hosts}; this landing did not wait for it to apply"
