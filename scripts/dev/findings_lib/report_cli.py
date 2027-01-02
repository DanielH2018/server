"""The subcommands that file and record on a finding: `open`, `touch`, `comment`, `remedy`, `close`.

`open` files a finding, or touches or reopens the issue its fingerprint matches; `touch`
records a re-observation; `comment` and `remedy` post a body file; `close` ends the issue as
fixed, refuted or accepted and releases whoever holds its claim. `findings.py`'s docstring
holds the rules these follow.
"""

import argparse
import dataclasses
import sys
from collections.abc import Callable
from datetime import date
from pathlib import Path

from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, example_command
from dev.findings_lib.gh_calls import (
    _create,
    _existing_labels,
    _load_issue,
    fill_missing,
    fingerprint_match,
    run,
    set_fields,
)
from dev.findings_lib.issue_model import (
    DOMAIN_FIELD,
    DOMAINS,
    ESCALATED_AT,
    KIND_TYPES,
    KINDS,
    NO_REOPEN,
    NOT_BEFORE_FIELD,
    SESSION_SOURCE,
    SEVERITIES,
    SEVERITY_FIELD,
    SEVERITY_OPTIONS,
    Issue,
    OPERATOR_ONLY,
    IssueState,
    fingerprint,
    now_iso,
    reobservations,
)
from dev.findings_lib.plans import (
    ClaimRefused,
    plan_add_blockers,
    plan_close,
    plan_comment,
    plan_hold,
    plan_open,
    plan_release_held,
    plan_remedy,
    plan_sync_labels,
    plan_touch,
)
from dev.findings_lib.withhold_cli import (
    print_blocker_hints,
    release_before_hold,
    split_refs,
)
from lib.exit_codes import FINDINGS_BAD_ARGS


def cmd_open(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``open`` subcommand: files, touches or reopens a finding's issue.

    Syncs labels first since ``gh issue create --label`` fails on a label the repo lacks,
    then reads the body file, computes the fingerprint, and runs whatever ``plan_open``
    decides.

    Args:
        args: parsed CLI namespace for the ``open`` subcommand.
        tools: the process boundaries every gh call goes through.

    Returns:
        The process exit code: 0 on success, 64 if the body file is missing, 3 if the
        fingerprint belongs to an issue closed as refuted or accepted.
    """
    if not args.body_file.is_file():
        sys.stderr.write(f"open: body file not found: {args.body_file}\n")
        return FINDINGS_BAD_ARGS
    body = args.body_file.read_text()
    blockers = split_refs(args.blocked_by)
    fp = fingerprint(args.title, args.file)
    labels, issue_type = ["claude"], KIND_TYPES[args.kind]
    fields = {SEVERITY_FIELD: SEVERITY_OPTIONS[args.severity]}
    if args.not_before:
        fields[NOT_BEFORE_FIELD] = args.not_before.isoformat()
    if args.domain:
        fields[DOMAIN_FIELD] = args.domain
    if args.no_vetted_remediation:
        labels.append("no-vetted-remediation")
    if args.reserve:
        labels.append(OPERATOR_ONLY)
    if args.review_leftover:
        labels.append("review-leftover")
    # `gh issue create --label` fails on a label the repo lacks, so `open` creates LABELS first.
    run(plan_sync_labels(_existing_labels(tools)), args.dry_run, tools)
    existing = fingerprint_match(fp, tools)
    outcome, code, plans = plan_open(
        existing,
        title=args.title,
        body=body,
        labels=labels,
        fp=fp,
        source=args.source,
        verify_by=args.verify_by,
    )
    if outcome == "created":
        if args.dry_run:
            run(plans, True, tools)
            set_fields("<new>", fields, tools, dry_run=True, issue_type=issue_type)
            if blockers:
                print(f"gh issue edit <new> --add-blocked-by {','.join(blockers)}")
            print(f"(dry-run) would create; fingerprint {fp}")
            print_blocker_hints(body, "<new>", blockers, tools)
            return 0
        url = _create(plans[0], tools)
        number = url.rsplit("/", 1)[-1]
        # `gh issue create` cannot set an issue field, so the fields and type are a second write;
        # re-running `open` repairs a failed one.
        set_fields(int(number), fields, tools, dry_run=False, issue_type=issue_type)
        if blockers:
            # `gh issue create` has no blocked-by flag, so the relationship is a second write.
            run(plan_add_blockers(int(number), blockers), False, tools)
        print(f"#{number} created  {url}")
        print_blocker_hints(body, number, blockers, tools)
        return 0
    # "created" is the only outcome for a missing issue, so every branch below has an `existing` to
    # name.
    assert existing is not None
    if outcome in NO_REOPEN:
        closed = (existing.closed_at or "?")[:10]
        print(f"#{existing.number} {outcome}: closed on {closed}; not reopened")
        return code
    if outcome == "reopened":
        # A `Closes #<n>` merge leaves the claim on the issue, and reopening would bring it back
        # live. Released as its own comment, so the body never carries two claim trailers, and
        # before the reopen, because a rerun on an open issue releases nothing.
        release = plan_release_held(
            existing, when=now_iso(), reason="reopened after a re-observation"
        )
        plans = [*plans[:-1], *release, plans[-1]]
    if blockers:
        plans += plan_add_blockers(existing.number, blockers)
    if args.no_vetted_remediation and "no-vetted-remediation" not in existing.labels:
        # Not re-added: `remedy` may have removed it on purpose.
        sys.stderr.write(
            f"open: #{existing.number} matched without `no-vetted-remediation`;"
            " --no-vetted-remediation applies only to a new issue\n"
        )
    if args.reserve and OPERATOR_ONLY not in existing.labels:
        # A matched issue would otherwise drop the flag silently.
        reopened = dataclasses.replace(existing, state=IssueState.OPEN)
        hold = plan_hold(reopened, OPERATOR_ONLY)
        # The reopen above has already released the claim.
        plans += hold if outcome == "reopened" else release_before_hold(existing, hold)
    run(plans, args.dry_run, tools)
    # One write sets every field, so an issue with no severity never got its date either.
    if existing.fields.get(SEVERITY_FIELD):
        day = fields.pop(NOT_BEFORE_FIELD, None)
        if day and existing.fields.get(NOT_BEFORE_FIELD) != day:
            sys.stderr.write(
                f"open: #{existing.number} matched without the date {day}; --not-before "
                "applies only to a new issue. To set it, run "
                f"`findings.py defer {existing.number} --until {day}`\n"
            )
    fill_missing(existing, fields, issue_type, tools, args.dry_run)
    print(f"#{existing.number} {outcome}  {existing.url}")
    return 0


def cmd_touch(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``touch`` subcommand: records a re-observation on an open issue.

    Args:
        args: parsed CLI namespace carrying ``number``, ``source``, ``body_file`` and
            ``dry_run``. A ``body_file`` replaces the body's detail with its text.
        tools: the process boundaries every gh call goes through.

    Returns:
        FINDINGS_BAD_ARGS if the body file is missing, 3 if the issue is already closed,
        0 otherwise.
    """
    if args.body_file and not args.body_file.is_file():
        sys.stderr.write(f"touch: body file not found: {args.body_file}\n")
        return FINDINGS_BAD_ARGS
    issue = _load_issue(args.number, tools)
    if not issue.is_open:
        terminal = sorted(NO_REOPEN & issue.labels)
        why = terminal[0] if terminal else "fixed"
        print(f"#{args.number} is closed ({why}); use open to re-file", file=sys.stderr)
        return 3
    detail = args.body_file.read_text() if args.body_file else ""
    run(plan_touch(issue, args.source, detail), args.dry_run, tools)
    escalated = reobservations(issue) + 1 == ESCALATED_AT
    print(f"#{args.number} touched{' and escalated' if escalated else ''}")
    return 0


def _post_body_file(
    args: argparse.Namespace,
    tools: FindingsTools,
    plan: Callable[[Issue, str], list[list[str]]],
    done: str,
) -> int:
    """Runs what `plan` makes of the issue and the text of `args.body_file`.

    Returns:
        FINDINGS_BAD_ARGS if the body file is missing, 3 if `plan` refuses, 0 otherwise.
    """
    if not args.body_file.is_file():
        sys.stderr.write(f"{args.cmd}: body file not found: {args.body_file}\n")
        return FINDINGS_BAD_ARGS
    issue = _load_issue(args.number, tools)
    try:
        plans = plan(issue, args.body_file.read_text())
    except ClaimRefused as exc:
        print(f"#{args.number} refused: {exc.reason}", file=sys.stderr)
        return 3
    run(plans, args.dry_run, tools)
    print(f"#{args.number} {done}")
    return 0


def cmd_comment(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``comment`` subcommand: posts a plain comment on a finding.

    Returns:
        FINDINGS_BAD_ARGS if the body file is missing, 3 if `plan_comment` refuses the
        issue or body, 0 otherwise.
    """
    return _post_body_file(args, tools, plan_comment, "commented")


def cmd_remedy(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``remedy`` subcommand: records a ruled remedy and removes `no-vetted-remediation`.

    Returns:
        FINDINGS_BAD_ARGS if the body file is missing; 3 if the issue is closed, lacks the
        label, or the remedy is refused as a comment; 0 otherwise.
    """
    return _post_body_file(
        args, tools, plan_remedy, "remedy recorded; no-vetted-remediation removed"
    )


def cmd_close(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``close`` subcommand: closes an issue as fixed, refuted or accepted.

    Args:
        args: parsed CLI namespace for the ``close`` subcommand.
        tools: the process boundaries every gh call goes through.

    Returns:
        `FINDINGS_BAD_ARGS` if ``--pr`` is combined with anything but ``--fixed``, or ``--reason`` is missing
        from a not-planned close; 0 otherwise.
    """
    outcome = "fixed" if args.fixed else "refuted" if args.refuted else "accepted"
    # argparse cannot express "--pr only with --fixed" across a mutually exclusive group.
    if outcome != "fixed" and args.pr:
        sys.stderr.write("close --pr goes with --fixed\n")
        return FINDINGS_BAD_ARGS
    if outcome != "fixed" and not args.reason:
        sys.stderr.write(
            f"close --{outcome} needs --reason: a bare verdict teaches the next run nothing\n"
        )
        return FINDINGS_BAD_ARGS
    if outcome != "fixed":
        # `gh issue edit --add-label` fails on a label the repo lacks, and the not-planned outcomes
        # are the only close that applies one.
        run(plan_sync_labels(_existing_labels(tools)), args.dry_run, tools)
    # Closing releases whoever holds the claim, not just the caller's worktree: a claim left on a
    # closed issue disappears from every view at once.
    issue = _load_issue(args.number, tools)
    plans = plan_release_held(
        issue, when=now_iso(), reason=f"closed as {outcome}", detach=False
    )
    plans += plan_close(
        args.number,
        outcome=outcome,
        is_open=issue.is_open,
        pr=args.pr,
        reason=args.reason,
        register=tools.repo,
        pr_repo=args.pr_repo,
    )
    run(plans, args.dry_run, tools)
    print(f"#{args.number} closed as {outcome}")
    return 0


def _open_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--title", required=True)
    parser.add_argument("--body-file", required=True, type=Path)
    parser.add_argument("--severity", required=True, choices=SEVERITIES)
    parser.add_argument("--kind", required=True, choices=KINDS)
    parser.add_argument("--domain", choices=DOMAINS)
    parser.add_argument(
        "--file",
        help="primary file:line the finding cites; the line is dropped from the fingerprint",
    )
    parser.add_argument(
        "--source", default=SESSION_SOURCE, help="review-<date> or session"
    )
    parser.add_argument("--no-vetted-remediation", action="store_true")
    parser.add_argument(
        "--verify-by",
        help="prose describing how to check whether this finding is fixed; `verify` prints "
        "it back and runs nothing",
    )
    parser.add_argument(
        "--not-before",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="withhold from `next` and `claim` until this date; for a finding whose own "
        "precondition (a metric window, a cron firing) is not met before it",
    )
    parser.add_argument(
        "--blocked-by",
        action="append",
        metavar="ISSUE",
        help="withhold from `next` and `claim` until this issue closes; for a finding that "
        "waits on other work rather than a date. Repeatable. On an issue the dedup matches, "
        "adds the blocker there too",
    )
    parser.add_argument(
        "--reserve",
        action="store_true",
        help="hold for the operator alone (`operator-only`): `next` withholds it and `claim` "
        "refuses it. On an issue the dedup matches, adds the label there too. For a hold "
        "the operator answers with one step, file first, then run `assist <n> --ask`",
    )
    parser.add_argument(
        "--review-leftover",
        action="store_true",
        help="a finding a fan-out review left after its fix round; `next` offers it after "
        "every fresh issue (#3958)",
    )


OPEN = Subcommand(
    name="open",
    help="file a finding, or touch/reopen the existing issue",
    example=example_command(
        "open --title 'Short title' --body-file /tmp/body.md --severity medium "
        "--kind gap --domain cicd"
    ),
    run=cmd_open,
    arguments=_open_arguments,
)


def _touch_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument("--source", default=SESSION_SOURCE)
    parser.add_argument(
        "--body-file",
        type=Path,
        help="when --source filed the issue, replace the body's detail above its verify-by "
        "section and trailer with this sighting's",
    )


TOUCH = Subcommand(
    name="touch",
    help="record a re-observation; the third sighting marks it escalated",
    example=example_command("touch 1234 --source review-2026-11-09"),
    run=cmd_touch,
    arguments=_touch_arguments,
)


def _comment_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument("--body-file", required=True, type=Path)


COMMENT = Subcommand(
    name="comment",
    help="post a plain comment: no label, no re-observation; a correction to an "
    "issue's body, say",
    example=example_command("comment 1234 --body-file /tmp/comment.md"),
    run=cmd_comment,
    arguments=_comment_arguments,
)


def _remedy_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument("--body-file", required=True, type=Path)


REMEDY = Subcommand(
    name="remedy",
    help="record a ruled remedy and remove `no-vetted-remediation`",
    run=cmd_remedy,
    arguments=_remedy_arguments,
)


def _close_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--fixed", action="store_true", help="a change fixed it")
    how.add_argument(
        "--refuted", action="store_true", help="a skeptic disproved the finding"
    )
    how.add_argument(
        "--accepted",
        action="store_true",
        help="true, but the operator chose to live with the trade-off; never reopened",
    )
    parser.add_argument("--pr", type=int, help="the PR that fixed it")
    parser.add_argument(
        "--pr-repo",
        metavar="OWNER/NAME",
        help="the repo --pr belongs to (default: DanielH2018/server)",
    )
    parser.add_argument(
        "--reason",
        help="required with --refuted (what disproved it) and with --accepted (why the "
        "trade-off stands)",
    )


CLOSE = Subcommand(
    name="close",
    help="close as fixed, refuted or accepted",
    example=example_command(
        "close 1234 --refuted --reason 'the cited line does not exist'"
    ),
    epilog="An issue normally closes as fixed from the fixing PR's `Closes #<n>`. `open` "
    "refuses to reopen a refuted or accepted issue, so the do-not-re-flag list does not "
    "carry either.",
    run=cmd_close,
    arguments=_close_arguments,
)
