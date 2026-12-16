"""The subcommands that withhold an issue from `next` and `claim`: `defer`, `block` and `manual`.

A date (`defer`), an open blocking issue (`block`) and the operator's reservation (`manual`)
each keep an issue out of `next` and make `claim` refuse it. `open --blocked-by` and
`open --manual` reach the same state at filing time, so `report_cli.py` imports the helpers
that turn `--on` values into refs, print the hints a body's waits produce, and release the
claim an issue marked manual still carries.
"""

import argparse
import subprocess
import sys
from datetime import date

from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, example_command
from dev.findings_lib.gh_calls import _load_issue, blocker_hints, run, set_fields
from dev.findings_lib.issue_model import NOT_BEFORE_FIELD, Issue, now_iso
from dev.findings_lib.plans import (
    ClaimRefused,
    plan_block,
    plan_defer,
    plan_manual,
    plan_release_held,
)
from lib.exit_codes import FINDINGS_BAD_ARGS


def split_refs(values: list[str] | None) -> list[str]:
    """``--on 1,2 --on 3`` as ``["1", "2", "3"]``; gh takes either spelling."""
    return [v.strip() for value in values or [] for v in value.split(",") if v.strip()]


def print_blocker_hints(
    body: str, own: int | str, blocked_by: list[str], tools: FindingsTools
) -> None:
    """Prints `blocker_hints` to stderr; a failed lookup costs the hint, never the write."""
    try:
        lines = blocker_hints(body, own, blocked_by, tools)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        sys.stderr.write(f"hint: could not look up what the body waits on: {exc}\n")
        return
    for line in lines:
        sys.stderr.write(line + "\n")


def release_for_manual(issue: Issue) -> list[list[str]]:
    # Load-bearing: `reap` skips `manual` issues, so a claim left on one would never be cleared.
    return plan_release_held(issue, when=now_iso(), reason="marked manual")


def cmd_defer(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``defer`` subcommand: sets, moves or clears an issue's not-before date.

    Returns:
        3 if the issue is closed, or ``--clear`` finds no deferral to clear; 0 otherwise.
    """
    issue = _load_issue(args.number, tools)
    try:
        plans = plan_defer(issue, until=args.until)
    except ClaimRefused as exc:
        print(f"#{args.number} refused: {exc.reason}", file=sys.stderr)
        return 3
    day = args.until.isoformat() if args.until else None
    set_fields(args.number, {NOT_BEFORE_FIELD: day}, tools, args.dry_run)
    run(plans, args.dry_run, tools)
    what = (
        "deferral cleared" if args.clear else f"deferred until {args.until.isoformat()}"
    )
    print(f"#{args.number} {what}")
    if not args.clear:
        print_blocker_hints(
            issue.body, args.number, [str(b.number) for b in issue.blockers], tools
        )
    return 0


def cmd_block(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``block`` subcommand: marks an issue blocked by others, or removes that.

    Returns:
        FINDINGS_BAD_ARGS if neither ``--on`` nor ``--clear`` was given; 3 if the issue is
        closed, names itself, or ``--clear`` finds no blocker; 0 otherwise.
    """
    on = split_refs(args.on)
    if not on and not args.clear:
        sys.stderr.write("block: need --on <issue>, or --clear\n")
        return FINDINGS_BAD_ARGS
    issue = _load_issue(args.number, tools)
    try:
        plans = plan_block(issue, on=on, clear=args.clear)
    except ClaimRefused as exc:
        print(f"#{args.number} refused: {exc.reason}", file=sys.stderr)
        return 3
    run(plans, args.dry_run, tools)
    what = "unblocked from" if args.clear else "blocked by"
    print(f"#{args.number} {what} {plans[0][-1].replace(',', ', ')}")
    return 0


def cmd_manual(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``manual`` subcommand: reserves an issue for the operator, or clears that.

    Returns:
        3 if the issue is closed, already `manual`, or ``--clear`` finds no label; 0 otherwise.
    """
    issue = _load_issue(args.number, tools)
    try:
        plans = plan_manual(issue, clear=args.clear)
    except ClaimRefused as exc:
        print(f"#{args.number} refused: {exc.reason}", file=sys.stderr)
        return 3
    if not args.clear:
        plans += release_for_manual(issue)
    run(plans, args.dry_run, tools)
    print(f"#{args.number} {'manual cleared' if args.clear else 'marked manual'}")
    return 0


def _defer_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    when = parser.add_mutually_exclusive_group(required=True)
    when.add_argument(
        "--until",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="the first day the issue may be offered again; replaces any earlier date",
    )
    when.add_argument(
        "--clear", action="store_true", help="remove the not-before date now"
    )


DEFER = Subcommand(
    name="defer",
    help="withhold an issue from `next` and `claim` until a date, or clear that",
    example=example_command("defer 1234 --until 2026-12-01"),
    run=cmd_defer,
    arguments=_defer_arguments,
)


def _block_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument(
        "--on",
        action="append",
        metavar="ISSUE",
        help="a blocking issue's number, or its URL in another repository; repeat it or "
        "comma-separate several. With --clear, removes only these",
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="remove the blockers now; every one of them when --on is not given",
    )


BLOCK = Subcommand(
    name="block",
    help="withhold an issue from `next` and `claim` until other issues close, or clear that",
    example=example_command("block 1234 --on 1200"),
    run=cmd_block,
    arguments=_block_arguments,
)


def _manual_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument(
        "--clear", action="store_true", help="remove `manual`; `next` offers it again"
    )


MANUAL = Subcommand(
    name="manual",
    help="reserve an issue for the operator, releasing any claim on it, or clear that",
    example=example_command("manual 1234"),
    run=cmd_manual,
    arguments=_manual_arguments,
)
