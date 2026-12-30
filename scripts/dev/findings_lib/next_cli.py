"""The `next` subcommand: the issues a session may pick up, and a count of what it withholds.

`findings_lib/claim.py:free_issues` decides the free set. With nothing free, this file lists
the waiting issues and asks for each reason to be checked. Otherwise it prints the set, with one
line for the issues a date or a blocker withholds, one for the issues an operator hold
withholds, and one for the issues an open project reserves, so no withheld issue leaves the
view without a count. `--asks` lists each `operator-assist` issue's ask, the lines a
coordinator passes to the operator.
"""

import argparse
import json
import sys


from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, add_milestone
from dev.findings_lib.claim import free_issues
from dev.findings_lib.gh_calls import open_pr_refs
from dev.findings_lib.holds import ask_lines
from dev.findings_lib.issue_model import (
    Issue,
    issue_rows,
    today_utc,
    waiting,
    waiting_line,
)
from dev.findings_lib.milestone_cli import open_issues
from lib.progress import count_line


# Printed under the waiting issues when they are all that is left.
_RECHECK = (
    "nothing is free: check whether the reason still holds for each waiting issue"
)


def waiting_summary(rows: list[dict]) -> list[str]:
    """The one line `next` prints in place of ``rows``' `waiting_line`s, none for no rows."""
    if not rows:
        return []
    kinds = count_line("blocked" if r["blocked_by"] else "deferred" for r in rows)
    return [f"{len(rows)} waiting ({kinds}); --waiting to list"]


def held_summary(issues: list[Issue], rows: list[dict], *, asks: bool) -> list[str]:
    """The lines `next` prints for the issues an operator hold withholds, none for no such issue.

    One count line, then, under ``asks``, one `holds.ask_lines` line per `operator-assist`
    issue.
    """
    held = [r for r in rows if r["hold"]]
    if not held:
        return []
    kinds = count_line(r["hold"] for r in held)
    hint = "" if asks else "; --asks to list the asks"
    lines = [f"{len(held)} held for the operator ({kinds}){hint}"]
    return lines + (ask_lines(issues, held) if asks else [])


def reserved_summary(rows: list[dict]) -> list[str]:
    """The one line `next` prints for the ``rows`` open projects reserve, none for no rows."""
    if not rows:
        return []
    projects = count_line(f"in `{r['project']}`" for r in rows)
    return [
        f'{len(rows)} reserved by a project ({projects}); --milestone "<title>" to list'
    ]


def cmd_next(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``next`` subcommand: prints the issues a session may pick up, best first.

    `claim.free_issues` decides the free set. On a failed worktree read it withholds every
    claimed issue rather than refusing like `reap`: `next` never writes, so it degrades to
    the more conservative read instead of refusing to answer at all.

    Args:
        args: parsed CLI namespace carrying ``limit``, ``json``, ``milestone``,
            ``waiting`` and ``asks``.
        tools: the process boundaries every gh call goes through.
    """
    issues = open_issues(args, tools)
    today = today_utc()
    rows, stale, reserved = free_issues(
        issues,
        tools,
        pr_refs=open_pr_refs(tools),
        today=today,
        milestone=args.milestone,
    )
    rows = rows[: args.limit]
    # Under `--json` the note goes to stderr: a waiting row inside the array would be claimed.
    tracked = tools.tracked()
    waiting_rows = waiting(issues, today=today, tracked=tracked)
    recheck = not rows and bool(waiting_rows)
    held_back = (
        (
            [waiting_line(r, today) for r in waiting_rows]
            if args.waiting or recheck
            else waiting_summary(waiting_rows)
        )
        + ([_RECHECK] if recheck else [])
        + held_summary(issues, issue_rows(issues, tracked), asks=args.asks)
        + reserved_summary(reserved)
    )
    if args.json:
        print(json.dumps(rows))
        for line in held_back:
            sys.stderr.write(line + "\n")
        return 0
    for line in held_back:
        print(line)
    for r in rows:
        stale_note = (
            f"  [stale claim by `{stale[r['number']]}`]" if r["number"] in stale else ""
        )
        # Offered, not withheld: a solo session works it. Only a fan-out batch may not.
        solo = "  [solo-only: cites fan-out tooling]" if r["solo_only"] else ""
        print(
            f"#{r['number']:<5} {r['severity'] or '-':<6} {r['domain'] or '-':<21} "
            f"{r['title']}{stale_note}{solo}"
        )
    if any(r["number"] in stale for r in rows):
        print(
            "note: a stale claim is released by `findings.py reap`; `claim` also reaps one "
            "before taking the issue"
        )
    if not rows:
        print("nothing to pick up")
    return 0


def _next_arguments(parser: argparse.ArgumentParser) -> None:
    # No default bound: a default limit would silently truncate the free set `next --json` returns.
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="show at most N issues; every pickable issue by default",
    )
    parser.add_argument("--json", action="store_true")
    add_milestone(parser)
    parser.add_argument(
        "--waiting",
        action="store_true",
        help="list the deferred and blocked issues one line each, in place of their count",
    )
    parser.add_argument(
        "--asks",
        action="store_true",
        help="list each `operator-assist` issue's ask, the step the operator owes, one line each",
    )


NEXT = Subcommand(
    name="next",
    help="issues a session may pick up, best first",
    run=cmd_next,
    arguments=_next_arguments,
)
