"""The subcommands that read or repair the whole register: `list`, `verify`, `sync-labels`, `sync-board`.

`list` prints the open findings, `verify` prints each finding's stored verify-by and runs
nothing, `sync-labels` creates any label the repo lacks, and `sync-board` makes each open
issue's Project board item agree with the issue.
"""

import argparse
import json
import sys

from dev.findings_lib import milestone
from dev.findings_lib.board import FAILED, UNCHANGED, UPDATED
from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, add_milestone, example_command
from dev.findings_lib.gh_calls import _existing_labels, _load_issue, load_issues, run
from dev.findings_lib.issue_model import (
    DOMAINS,
    SEVERITIES,
    is_deferred_row,
    issue_rows,
    sort_key,
    today_utc,
)
from dev.findings_lib.milestone_cli import open_issues
from dev.findings_lib.plans import plan_sync_labels
from dev.findings_lib.verify import verification_report
from lib.exit_codes import FINDINGS_BAD_ARGS
from lib.progress import count_line


def cmd_list(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``list`` subcommand: prints open findings as a table or JSON.

    Open only. A closed read crossed gh's 1000-issue cap and a 120s tool timeout, so past
    findings are `history`'s search (findings_lib/history_cli.py).

    Args:
        args: parsed CLI namespace carrying ``json``, ``severity``, ``domain``,
            ``milestone`` and ``limit``.
        tools: the process boundaries the issue read goes through.
    """
    issues = open_issues(args, tools)
    held = milestone.reservations(issues, tools.owner_name, gh_json=tools.gh_json)
    rows = sorted(issue_rows(issues, tools.tracked()), key=sort_key)
    for r in rows:
        project = held.get(r["number"])
        r["project"] = project["title"] if project else None
    rows = [
        r
        for r in rows
        if args.severity in (None, r["severity"]) and args.domain in (None, r["domain"])
    ]
    shown = rows if args.limit is None else rows[: args.limit]
    cut = f"{len(rows) - len(shown)} more; raise --limit or drop it"
    today = today_utc()
    if args.json:
        print(json.dumps(shown))
        if len(shown) < len(rows):
            sys.stderr.write(cut + "\n")
        return 0
    print(f"{len(rows)} open: {count_line(r['severity'] or '-' for r in rows)}")
    for r in shown:
        flags = "".join(
            f" [{f}]"
            for f, on in (
                ("escalated", r["escalated"]),
                ("refuted", r["refuted"]),
                ("accepted", r["accepted"]),
                ("no-vetted-remediation", r["no_vetted_remediation"]),
                ("verify-by", r["verify_by"]),
                (r["hold"] or "", bool(r["hold"])),
                # Shown only while it still withholds: past its date the label is inert.
                (f"deferred until {r['not_before']}", is_deferred_row(r, today)),
                (f"blocked by {', '.join(r['blocked_by'])}", bool(r["blocked_by"])),
                (f"claimed:{r['claimed']}", bool(r["claimed"])),
                (f"project:{r['project']}", bool(r["project"])),
            )
            if on
        )
        print(
            f"#{r['number']:<5} {r['severity'] or '-':<6} {r['kind'] or '-':<11} "
            f"{r['domain'] or '-':<21} since {r['first_seen']} x{r['reobservations']}{flags}  {r['title']}"
        )
    if len(shown) < len(rows):
        print(cut)
    return 0


def cmd_verify(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``verify`` subcommand: prints how to check each finding, and runs nothing.

    A verify-by is prose, so this command reports and does not decide. It executes no stored
    text, reaches no verdict, and closes nothing — closing stays with `close`, where a human
    or an agent chooses it after doing what the instructions describe.

    Args:
        args: parsed CLI namespace carrying ``all`` and ``numbers``.
        tools: the process boundaries the issue reads go through.

    Returns:
        64 if neither or both of ``--all``/issue numbers were given, 0 otherwise.
    """
    if args.all and args.numbers:
        sys.stderr.write("verify: pass --all or issue numbers, not both\n")
        return FINDINGS_BAD_ARGS
    if not args.all and not args.numbers:
        sys.stderr.write("verify: need --all or at least one issue number\n")
        return FINDINGS_BAD_ARGS
    issues = (
        load_issues("open", tools)
        if args.all
        else [_load_issue(n, tools) for n in args.numbers]
    )
    print(verification_report(issues))
    return 0


def cmd_sync_labels(args: argparse.Namespace, tools: FindingsTools) -> int:
    plans = plan_sync_labels(_existing_labels(tools))
    run(plans, args.dry_run, tools)
    print(f"sync-labels: {len(plans)} label(s) created")
    return 0


def cmd_sync_board(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles ``sync-board``: makes each named issue's board item, or every open one's, agree.

    The backfill for issues filed while nothing wrote the board, and the repair for a field
    someone changed on the board by hand or a write that failed.

    Returns:
        1 if any issue's board item could not be synced, 0 otherwise.
    """
    numbers = args.numbers or [i.number for i in load_issues("open", tools)]
    outcomes = tools.sync_board(numbers, tools.repo, dry_run=args.dry_run)
    counts: dict[str, int] = dict.fromkeys((UPDATED, UNCHANGED, FAILED), 0)
    for outcome, _ in outcomes.values():
        counts[outcome] += 1
    verb = "would update" if args.dry_run else "updated"
    print(
        f"{len(outcomes)} issues: {counts[UPDATED]} {verb}, "
        f"{counts[UNCHANGED]} unchanged, {counts[FAILED]} failed"
    )
    for n in sorted(outcomes):
        outcome, detail = outcomes[n]
        if outcome != UNCHANGED:
            print(f"#{n} {'failed: ' if outcome == FAILED else ''}{detail}")
    return 1 if counts[FAILED] else 0


def _list_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--severity", choices=SEVERITIES, help="only this severity")
    parser.add_argument("--domain", choices=DOMAINS, help="only this domain")
    add_milestone(parser)
    parser.add_argument(
        "--limit",
        type=int,
        help="print at most N findings, most severe first; a cut-off prints how many "
        "more there are. Every finding by default",
    )


LIST = Subcommand(
    name="list",
    help="the open findings, for the review skill; marks held, deferred and claimed "
    "issues rather than hiding any. Past findings are `history`",
    example=example_command("list --severity high --limit 20"),
    run=cmd_list,
    arguments=_list_arguments,
)


def _verify_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "numbers", nargs="*", type=int, help="issue numbers to report on"
    )
    parser.add_argument(
        "--all", action="store_true", help="report on every open finding"
    )


VERIFY = Subcommand(
    name="verify",
    help="print each finding's stored instructions for how to verify it; runs nothing",
    run=cmd_verify,
    arguments=_verify_arguments,
)


SYNC_LABELS = Subcommand(
    name="sync-labels",
    help="create any missing label",
    run=cmd_sync_labels,
)


def _sync_board_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "numbers",
        nargs="*",
        type=int,
        help="issues to sync; every open one when omitted",
    )


SYNC_BOARD = Subcommand(
    name="sync-board",
    help="make each open issue's Project board item match its state and labels",
    example=example_command("sync-board [688 701] [--dry-run]"),
    run=cmd_sync_board,
    arguments=_sync_board_arguments,
)
