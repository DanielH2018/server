"""What `findings.py` decides to do, as gh argv nobody has run yet.

Every command in `findings.py` plans first and runs second, so the decision — file, touch,
reopen, refuse, close — is a pure function of the issue it was handed. `--dry-run`
prints what these return; `gh_calls.run` is the only thing that executes them.
"""

from datetime import date


from collections.abc import Callable, Mapping

from dev.findings_lib.milestone import (
    branch_of,
    is_group,
    is_project,
    keeps_its_issues,
)
from dev.findings_lib.holds import ASK_PREFIX
from dev.findings_lib.issue_model import (
    LABELS,
    OPERATOR_ASSIST,
    OPERATOR_ONLY,
    NO_REOPEN,
    NOT_PLANNED_PREFIX,
    PR_REPO,
    SESSION_SOURCE,
    _REOBSERVED,
    Issue,
    claim_comment,
    detail_of,
    fold_marker,
    ordered_comments,
    release_comment,
    reobservations,
    _one_line,
    trailer,
    verify_by_section,
    with_detail,
)


def plan_sync_labels(existing: set[str]) -> list[list[str]]:
    plans = []
    for name, (colour, desc) in LABELS.items():
        if name not in existing:
            plans.append(
                ["label", "create", name, "--color", colour, "--description", desc]
            )
    return plans


def plan_defer(issue: Issue, *, until: date | None) -> list[list[str]]:
    """Plans the gh argv that records setting, moving or clearing ``issue``'s not-before date.

    The date itself is the Not Before issue field, which the caller sets with
    `gh_calls.set_fields`. This plans the comment the thread reads later.

    Args:
        until: the first day the issue may be offered again, or None to clear the deferral.

    Raises:
        ClaimRefused: the issue is closed, or clearing an issue that carries no deferral.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to defer")
    if until is None and issue.not_before is None:
        raise ClaimRefused("not deferred — no Not Before date to clear")
    n = str(issue.number)
    note = (
        "Deferral cleared." if until is None else f"Deferred until {until.isoformat()}."
    )
    return [["issue", "comment", n, "--body", note]]


def plan_block(issue: Issue, *, on: list[str], clear: bool) -> list[list[str]]:
    """Plans the gh argv that marks ``issue`` blocked by other issues, or removes that.

    Writes GitHub's native "blocked by" relationship. `next` and `claim` withhold the issue
    while any blocker is open, and it frees itself when the last one closes, so a block
    never needs clearing for that.

    Args:
        on: the blocking issues, each a number or an issue URL (another repository's
            issue needs the URL). With ``clear``, an empty list removes every blocker.
        clear: remove the relationship instead of adding it.

    Raises:
        ClaimRefused: the issue is closed, would block itself, or ``clear`` finds no
            blocker to remove.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to block")
    n = str(issue.number)
    if not clear:
        return plan_add_blockers(issue.number, on)
    if not on:
        on = [b.url or str(b.number) for b in issue.blockers]
        if not on:
            raise ClaimRefused("not blocked — no blocker to remove")
    return [["issue", "edit", n, "--remove-blocked-by", ",".join(on)]]


def plan_add_blockers(number: int, on: list[str]) -> list[list[str]]:
    """Plans the gh argv that records each of ``on`` as blocking issue ``number``.

    `open` calls it for an issue it has just created; `plan_block` for one it has read.

    Raises:
        ClaimRefused: ``on`` names the issue itself.
    """
    if str(number) in on:
        raise ClaimRefused("an issue cannot block itself")
    return [["issue", "edit", str(number), "--add-blocked-by", ",".join(on)]]


def plan_release_held(
    issue: Issue, *, when: str, reason: str, detach: bool = True
) -> list[list[str]]:
    """The gh argv releasing whatever claim ``issue`` carries, or ``[]`` when it carries none.

    Releases whoever holds it, not just the caller's own worktree. `claims`, `reap` and
    `next` all read OPEN issues, so a claim left on a closed one is invisible to every view
    at once — wrong rather than merely stale, and unreapable.

    Shared by `close`, `open`'s reopen path, `assist` and `reserve`. A `Closes #<n>` merge strands
    a claim too, and `plan_open` reopening that issue for a later re-observation brought the
    stale claim back LIVE, blocking `claim` and withholding the issue from `next` for as long
    as the claiming worktree existed.

    ``detach=False`` keeps the issue in its session milestone. `close` passes it, because
    a closed issue is that session's finished work.
    """
    held = issue.holder
    if not held:
        return []
    return plan_release(issue, worktree=held, when=when, reason=reason, detach=detach)


def plan_hold(issue: Issue, label: str, *, ask: str = "") -> list[list[str]]:
    """Plans the gh argv that puts the operator hold ``label`` on ``issue``.

    `next` withholds a held issue and `claim` refuses one. Unlike a Not Before date, nothing
    expires a hold: `plan_lift` is the only way back. `operator-only` replaces an
    `operator-assist` hold in the same edit, so an issue carries one. The reverse is refused:
    turning the operator's own hold into one an agent may lift is the operator's step. An
    `operator-assist` hold posts ``ask`` as an `Operator ask:` comment, which `next --asks`
    reads back; asking again on an issue already held that way posts the new ask alone.
    Releasing a claim the issue already carries is the caller's job
    (`withhold_cli.release_before_hold`). On an issue with no hold yet, the label edit is the
    last entry.

    Raises:
        ClaimRefused: the issue is closed, an `operator-assist` hold has no ``ask``, or the
            issue is already `operator-only`.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to hold")
    n = str(issue.number)
    ask = _one_line(ask).strip()
    if label == OPERATOR_ASSIST and not ask:
        raise ClaimRefused("an `operator-assist` hold needs the operator's ask")
    if OPERATOR_ONLY in issue.labels:
        raise ClaimRefused(
            f"already `{OPERATOR_ONLY}` — only the operator changes that hold, "
            f"with `reserve {n} --clear`"
        )
    if label == OPERATOR_ASSIST:
        body = (
            f"{ASK_PREFIX} {ask}\n\n"
            f"`next` and `claim` skip it until `assist {n} --done` records the answer."
        )
    else:
        body = (
            "Held for the operator (`operator-only`): `next` and `claim` skip it, and only "
            "the operator lifts the label."
        )
    comment = ["issue", "comment", n, "--body", body]
    if label in issue.labels:
        return [comment]
    edit = ["issue", "edit", n, "--add-label", label]
    if OPERATOR_ASSIST in issue.labels:
        edit += ["--remove-label", OPERATOR_ASSIST]
    # Comment first: a rerun refuses an `operator-only` issue, so a failed comment would be lost.
    return [comment, edit]


def plan_lift(issue: Issue, label: str, *, answer: str = "") -> list[list[str]]:
    """Plans the gh argv that lifts the operator hold ``label`` off ``issue``.

    Lifting `operator-assist` records the operator's ``answer`` in the thread. It refuses an
    issue that also carries `operator-only`, so the `assist` verb can never lift the hold only
    the operator lifts.

    Raises:
        ClaimRefused: the issue is closed, lacks ``label``, an `operator-assist` lift has no
            ``answer``, or it carries `operator-only` when ``label`` is `operator-assist`.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to lift")
    n = str(issue.number)
    if label == OPERATOR_ASSIST and OPERATOR_ONLY in issue.labels:
        raise ClaimRefused(
            f"labelled `{OPERATOR_ONLY}` — only the operator lifts it, with `reserve {n} --clear`"
        )
    if label not in issue.labels:
        raise ClaimRefused(f"no `{label}` label to lift")
    answer = _one_line(answer).strip()
    if label == OPERATOR_ASSIST:
        if not answer:
            raise ClaimRefused("lifting `operator-assist` needs the operator's answer")
        body = f"Operator answered: {answer}\n\n`next` may offer it again."
    else:
        body = "Operator-only hold lifted: `next` may offer it again."
    # Comment first: once the label is gone a rerun refuses, so a failed comment would be lost.
    return [
        ["issue", "comment", n, "--body", body],
        ["issue", "edit", n, "--remove-label", label],
    ]


def plan_remedy(issue: Issue, remedy: str) -> list[list[str]]:
    """Plans the gh argv that records a ruled remedy on ``issue`` and removes `no-vetted-remediation`.

    The reverse of `open --no-vetted-remediation`. The remedy is posted as a comment the
    fan-out brief carries (`fanout_lib/brief.py:operator_comments`), so the session that
    picks the issue up reads what was ruled.

    Raises:
        ClaimRefused: the issue is closed, does not carry the label, or the remedy is
            empty, or `plan_comment` refuses it.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to rule on")
    if "no-vetted-remediation" not in issue.labels:
        raise ClaimRefused("no `no-vetted-remediation` label to remove")
    if not remedy.strip():
        raise ClaimRefused("the remedy is empty")
    comment = plan_comment(issue, f"Vetted remedy: {remedy.strip()}")
    edit = [
        "issue",
        "edit",
        str(issue.number),
        "--remove-label",
        "no-vetted-remediation",
    ]
    # Comment first: once the label is gone a rerun refuses, so a failed comment would be lost.
    return [*comment, edit]


def plan_touch(issue: Issue, source: str, detail: str = "") -> list[list[str]]:
    """A re-observation is one comment; `issue_rows` derives `escalated` from their count.

    A non-blank ``detail`` first replaces the body's detail when ``source`` filed the issue,
    so a reader of the body sees this sighting's facts rather than the filing's. On any other
    issue the touch is the comment alone. The body goes first: a rerun after a failed
    comment rewrites the same body and posts the comment it missed.
    """
    n = str(issue.number)
    note = f"{_REOBSERVED} by {source} (sighting {reobservations(issue) + 2})."
    body = with_detail(issue.body, detail, source) if detail.strip() else None
    if body is None:
        return [["issue", "comment", n, "--body", note]]
    return [
        ["issue", "edit", n, "--body", body],
        ["issue", "comment", n, "--body", f"{note} The body carries its detail."],
    ]


def plan_comment(issue: Issue, body: str) -> list[list[str]]:
    """Plans the gh argv that posts ``body`` on ``issue`` as a plain comment.

    It adds no label and counts as no re-observation. A closed issue takes one too, since a
    correction to its record is still worth keeping.

    Raises:
        ClaimRefused: the issue is outside the register, the body is blank, or the body
            carries a marker the register folds back into state (`fold_marker`).
    """
    if "claude" not in issue.labels:
        raise ClaimRefused("not in the register — no `claude` label")
    if not body.strip():
        raise ClaimRefused("the body is empty")
    marker = fold_marker(body)
    if marker is not None:
        raise ClaimRefused(
            f"the body carries {marker}, which the register would read as state; "
            "use the verb that owns it"
        )
    return [["issue", "comment", str(issue.number), "--body", body]]


class ClaimRefused(Exception):
    """The issue will not accept this claim or release.

    Carries the operator-facing reason, which `cmd_claim` prints before exiting 3 — the
    same exit code every other "nothing was written because the issue refuses it" path uses.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def bars_claim(project: Mapping[str, object], launched_by: str | None) -> bool:
    """Whether ``project`` refuses a claim by a batch the branch ``launched_by`` launched.

    A project does not bar a batch its own branch launched. None launched nothing.
    """
    return launched_by is None or branch_of(project) != launched_by


def plan_claim(
    issue: Issue,
    *,
    worktree: str,
    when: str,
    today: date,
    open_milestones: frozenset[int],
    milestone: str | None = None,
    reserved_by: Mapping[str, object] | None = None,
    launched_by: str | None = None,
    closing_heads: frozenset[str] = frozenset(),
    continues: str | None = None,
    holder_is_stale: Callable[[], bool] = lambda: False,
) -> list[list[str]]:
    """Plans the gh argv to claim ``issue`` for ``worktree``: the comment first, then the edits.

    ``closing_heads`` holds the head branch of each open PR whose body closes the issue, by
    `issue_model.pr_refs`, the read `next` withholds such an issue on. ``continues`` names
    the branch of the PR the claim goes on to finish: a fan-out relaunch continues its own
    batch's PR (`fanout_lib.launch.pr_to_continue`). A PR on that branch does not refuse the
    claim, and any other closing PR does.

    ``milestone`` is the title of the worktree's session milestone, which an issue edit
    files the issue under. None, for a branch that never ran `milestone start`, files it
    under nothing. An issue in another branch's open project stays there, and so does one
    in an open milestone these tools did not make, such as one the operator set by hand:
    `plan_release` would not put it back. One a closed milestone left behind moves.

    ``open_milestones`` holds the numbers of the repo's open milestones, from
    `milestone.open_numbers`. Only an issue in a milestone no branch owns reads it.

    ``reserved_by`` is the open project that `milestone.reservations` says reserves the
    issue against ``worktree``, or None. A claim ``worktree`` already holds stands.

    ``launched_by`` is the branch of the fan-out that launched ``worktree``, which
    `place launch` names for another repo's batch. A project that branch owns does not bar
    the claim, and the issue stays in the project.

    ``holder_is_stale`` is asked only when another worktree's claim is what stands in the
    way. True plans the claim, which the caller posts after releasing that one.

    The comment is the whole claim. `findings.main` then syncs the issue's board Status to
    In Progress.

    Returns an EMPTY list when ``worktree`` already holds the claim and the issue is filed
    under ``milestone``, so re-running a claim is idempotent rather than a second comment on
    the same thread. A reclaim whose milestone edit failed plans that edit alone.

    Raises:
        ClaimRefused: the issue is closed, lacks the `claude` label, carries an operator hold,
            carries a Not Before date after ``today``, has an open blocker, sits in
            another branch's open project, another worktree holds it live, or an open
            PR closes it.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to work")
    names = issue.labels
    # Outside the register, `claims`, `reap` and `next` cannot see the claim, so refuse it.
    if "claude" not in names:
        raise ClaimRefused(
            "not in the register — no `claude` label, so `claims`, `reap` and `next` "
            "would all be blind to the claim"
        )
    if issue.hold == OPERATOR_ONLY:
        raise ClaimRefused(
            f"labelled `{OPERATOR_ONLY}` — the operator's own; only they lift the label"
        )
    if issue.hold == OPERATOR_ASSIST:
        raise ClaimRefused(
            f"labelled `{OPERATOR_ASSIST}` — waits on the operator's ask; "
            f'`assist {issue.number} --done "<their answer>"` lifts it once they answer'
        )
    day = issue.not_before
    if day is not None and today < day:
        raise ClaimRefused(
            f"deferred until {day.isoformat()} — `defer {issue.number} --clear` lifts it"
        )
    blockers = issue.open_blockers
    if blockers:
        raise ClaimRefused(
            f"blocked by {', '.join(blockers)} — it frees itself when they close; "
            f"`block {issue.number} --clear` lifts it"
        )
    n = str(issue.number)
    filed = issue.milestone_title == milestone
    kept = keeps_its_issues(issue.milestone, open_milestones)
    file_under = (
        [["issue", "edit", n, "--milestone", milestone]]
        if milestone and not filed and not kept and not reserved_by
        else []
    )
    held = issue.holder
    if held == worktree:
        return file_under
    if reserved_by and bars_claim(reserved_by, launched_by):
        owner = branch_of(reserved_by)
        raise ClaimRefused(
            f"reserved by project `{reserved_by['title']}` of `{owner}` — only that "
            "branch, or a batch it launches, claims from its backlog; "
            f"`milestone remove {n} --worktree {owner}` takes it out"
        )
    if held and not holder_is_stale():
        raise ClaimRefused(f"already claimed by `{held}`")
    if closing_heads - {continues}:
        raise ClaimRefused(
            "an open PR closes it — the work is done and waits to land; "
            "`next` withholds it too"
        )
    return [
        ["issue", "comment", n, "--body", claim_comment(worktree, when)],
        *file_under,
    ]


def plan_release(
    issue: Issue,
    *,
    worktree: str,
    when: str,
    reason: str | None,
    detach: bool = True,
) -> list[list[str]]:
    """Plans the gh argv to release ``worktree``'s claim on ``issue``.

    Takes the issue out of ``worktree``'s session milestone unless ``detach`` is False. A
    milestone the operator set, or another session's, is left alone. So is a project
    milestone, whose backlog the released issue goes back to.

    Raises:
        ClaimRefused: nobody holds the issue, or somebody else holds it. One session
            releasing another's claim is always a mistake, so it is refused rather than
            allowed with a warning.
    """
    n = str(issue.number)
    held = issue.holder
    if held is None:
        raise ClaimRefused("not claimed")
    if held != worktree:
        raise ClaimRefused(f"claimed by `{held}`, not by `{worktree}`")
    filed_in = issue.milestone
    detach_plan = (
        [["issue", "edit", n, "--remove-milestone"]]
        if detach and branch_of(filed_in) == worktree and not is_project(filed_in)
        else []
    )
    return [
        ["issue", "comment", n, "--body", release_comment(worktree, when, reason)],
        *detach_plan,
    ]


def plan_milestone_add(
    issue: Issue, project: dict, open_milestones: frozenset[int]
) -> list[list[str]]:
    """Plans the gh argv that files ``issue`` in the backlog of the milestone ``project``.

    An issue left in a closed milestone is free, as it is to `next --milestone none`, and
    the edit moves it.

    Args:
        issue: the register issue to file.
        project: the open project or group to file it in.
        open_milestones: the numbers of the repo's open milestones, from
            `milestone.open_numbers`.

    Returns:
        The argv to run, or an empty list when the issue is already there.

    Raises:
        ClaimRefused: the issue is closed, outside the register, claimed, or held by
            another open milestone, whoever made that one. The reason names the command
            that frees it.
    """
    if not issue.is_open:
        raise ClaimRefused("closed — nothing to work")
    if "claude" not in issue.labels:
        raise ClaimRefused(
            "not in the register — no `claude` label, so `next` is blind to it"
        )
    title = issue.milestone_title
    if title == project["title"]:
        return []
    if issue.milestone and issue.milestone.get("number") in open_milestones:
        raise ClaimRefused(f"in milestone `{title}` — {_freed_by(issue)}")
    held = issue.holder
    if held:
        raise ClaimRefused(f"claimed by `{held}` — a backlog holds unclaimed issues")
    return [["issue", "edit", str(issue.number), "--milestone", project["title"]]]


def _freed_by(issue: Issue) -> str:
    """The way to take ``issue`` out of the open milestone it sits in, as a phrase."""
    owner, title = branch_of(issue.milestone), issue.milestone_title
    if is_project(issue.milestone):
        return f"`milestone remove {issue.number} --worktree {owner}` frees it"
    if owner:
        return f"it is `{owner}`'s claimed work; `release` frees it"
    if issue.milestone is not None and is_group(issue.milestone):
        return f'`milestone remove {issue.number} --group "{title}"` frees it'
    return "the tools do not own that milestone; take it out by hand"


def plan_milestone_remove(issue: Issue, project: dict) -> list[list[str]]:
    """Plans the gh argv that takes ``issue`` out of the milestone ``project``.

    Raises:
        ClaimRefused: the issue is not in that milestone, or a worktree holds its claim.
    """
    if issue.milestone_title != project["title"]:
        raise ClaimRefused(f"not in `{project['title']}`")
    held = issue.holder
    if held:
        raise ClaimRefused(f"claimed by `{held}` — `release` it first")
    return [["issue", "edit", str(issue.number), "--remove-milestone"]]


def plan_open(
    existing: Issue | None,
    *,
    title: str,
    body: str,
    labels: list[str],
    fp: str,
    source: str,
    verify_by: str | None = None,
) -> tuple[str, int, list[list[str]]]:
    """Plans the gh argv to file, touch or reopen a finding, given its matching issue.

    Args:
        existing: the issue matching this finding's fingerprint, or None if it is new.
        title: issue title.
        body: issue body, before the verify-by section and the fingerprint/source trailer
            are appended. A reopen also writes it over the matched body's detail when
            ``source`` filed that issue and is not the shared `SESSION_SOURCE`. A touch, and
            a reopen that does not rewrite, leave the body alone and post this body as a
            `refiled_comment`, which the fan-out brief carries, unless it matches the
            matched issue's detail or its last re-filed comment, or carries a marker the
            register folds into state.
        labels: labels to apply on create. Of these, only `review-leftover` is also added
            to a matched issue that lacks it.
        fp: the finding's fingerprint.
        source: the review or session that produced this finding.
        verify_by: prose describing how to check whether the finding is fixed, which
            `verify` prints back; stored only when creating a new issue.

    The severity and not-before date are issue fields, which `gh issue create` cannot set,
    so the caller writes them once the issue exists.

    Returns:
        A ``(outcome, exit_code, plans)`` tuple: outcome is one of ``created``, ``touched``,
        ``reopened``, ``refuted`` or ``accepted``; exit_code is 3 for the last two, which
        are the terminal closes nothing reopens; plans is the gh argv list to run. A
        ``reopened`` plan ends with the reopen, and whatever a rerun on an open issue would
        skip goes before it.
    """
    if existing is None:
        full_body = body
        if verify_by:
            full_body += verify_by_section(verify_by)
        full_body += trailer(fp, source)
        argv = [
            "issue",
            "create",
            "--title",
            title,
            "--body",
            full_body,
        ]
        for lab in labels:
            argv += ["--label", lab]
        return "created", 0, [argv]
    n = str(existing.number)
    names = existing.labels
    terminal = sorted(NO_REOPEN & names)
    if not existing.is_open and terminal:
        return terminal[0], 3, []
    leftover = "review-leftover" in labels and "review-leftover" not in names
    relabel = (
        [["issue", "edit", n, "--add-label", "review-leftover"]] if leftover else []
    )
    if not existing.is_open:
        note = f"{_REOBSERVED} by {source} after it was closed as fixed: treat as a regression."
        # Every session shares SESSION_SOURCE, so it never proves one session wrote the body.
        # DECIDED: a reopen rewrites only its own source's detail; any other re-file posts its
        # body as a comment, as a touch does (operator ruling 2026-12-17).
        refreshed = (
            None
            if source == SESSION_SOURCE
            else with_detail(existing.body, body, source)
        )
        edit = [] if refreshed is None else [["issue", "edit", n, "--body", refreshed]]
        if edit:
            note += " The body carries its detail."
        refile = [] if edit else _plan_refile(existing, body, source)
        # Reopen last: a rerun on an open issue only touches it, so a failed note would be lost.
        return (
            "reopened",
            0,
            [
                *edit,
                ["issue", "comment", n, "--body", note],
                *refile,
                *relabel,
                ["issue", "reopen", n],
            ],
        )
    return (
        "touched",
        0,
        plan_touch(existing, source) + _plan_refile(existing, body, source) + relabel,
    )


# Opens the comment `open` posts with a re-filed body. The fan-out brief keeps it, unlike `Re-observed`.
REFILED = "Re-filed by "


def refiled_comment(source: str, detail: str) -> str:
    """The comment `open` posts when it re-files ``detail`` on an issue it leaves unedited."""
    return f"{REFILED}{source}:\n\n{detail.strip()}"


def last_refiled_detail(issue: Issue) -> str | None:
    """The detail of the last operator `refiled_comment` on ``issue``, or None when it has none."""
    for c in reversed(ordered_comments(issue.comments)):
        text = c.body.replace("\r\n", "\n")
        if c.by_operator and text.startswith(REFILED) and "\n\n" in text:
            return text.split("\n\n", 1)[1].strip()
    return None


def _plan_refile(issue: Issue, body: str, source: str) -> list[list[str]]:
    # DECIDED: a re-file never rewrites an open issue's body, since any session could then
    # overwrite another's analysis; it posts the body as a comment (operator ruling 2026-12-17).
    detail = body.replace("\r\n", "\n").strip()
    seen = {detail_of(issue.body), last_refiled_detail(issue)}
    comment = refiled_comment(source, detail)
    if not detail or detail in seen or fold_marker(comment) is not None:
        return []
    return [["issue", "comment", str(issue.number), "--body", comment]]


def plan_close(
    number: int,
    *,
    outcome: str,
    is_open: bool,
    pr: int | None = None,
    reason: str | None = None,
    comment: str | None = None,
    register: str | None = None,
    pr_repo: str | None = None,
) -> list[list[str]]:
    """Plans the gh argv to close an issue as fixed, refuted or accepted.

    Args:
        number: the issue number.
        outcome: one of ``fixed`` (closed as completed), ``refuted`` (a skeptic disproved it)
            or ``accepted`` (true, and the operator chose to live with it). The last two
            close as not planned and add a label of the same name.
        is_open: whether the issue is still open. GitHub drops the comment of a close on a
            closed issue, so there the reason goes on as a comment of its own.
        pr: the PR that fixed it, included in the close comment when given.
        reason: required for every outcome but ``fixed``; what disproved the finding, or why
            the trade-off was accepted.
        comment: overrides the default close comment, for a caller that has something to
            record other than the PR that fixed the finding.
        register: the issue's `OWNER/NAME`, or None for `PR_REPO`.
        pr_repo: the repo `pr` belongs to, or None for `PR_REPO`. The comment qualifies the PR
            when it differs from the register, because a bare `#N` links the register's own PR N.

    Raises:
        KeyError: if ``outcome`` is not one of the three names.
    """
    n = str(number)
    if outcome == "fixed":
        where = pr_repo or PR_REPO
        ref = (
            f"#{pr}"
            if where.lower() == (register or PR_REPO).lower()
            else f"{where}#{pr}"
        )
        by = f" by PR {ref}" if pr else ""
        text = comment or f"Fixed{by}."
        return [["issue", "close", n, "--reason", "completed", "--comment", text]]
    ruling = f"{NOT_PLANNED_PREFIX[outcome]}: {reason}"
    record = (
        ["issue", "close", n, "--reason", "not planned", "--comment", ruling]
        if is_open
        else ["issue", "comment", n, "--body", ruling]
    )
    return [["issue", "edit", n, "--add-label", outcome], record]
