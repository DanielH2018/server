"""The subcommands that withhold an issue from `next` and `claim`: `defer`, `block`, `assist`, `reserve`.

A date (`defer`), an open blocking issue (`block`) and an operator hold (`assist` puts
`operator-assist` on, `reserve` puts `operator-only` on) each keep an issue out of `next` and
make `claim` refuse it. `open --blocked-by` and `open --reserve` reach the same state at filing
time, so `report_cli.py` imports the helpers that turn `--on` values into refs, print the hints
a body's waits produce, and release the claim a newly held issue still carries.

`assist --done` and `reserve --clear` are separate verbs on purpose: an agent may lift
`operator-assist` once the operator answers, and only the operator lifts `operator-only`.
`plan_lift` refuses `assist --done` on an `operator-only` issue, so a rule that admits the
`assist` verb admits nothing the operator holds alone.
"""

import argparse
from collections.abc import Callable
import subprocess
import sys
from datetime import date

from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, example_command
from dev.findings_lib.gh_calls import _load_issue, blocker_hints, run, set_fields
from dev.findings_lib.issue_model import (
    NOT_BEFORE_FIELD,
    OPERATOR_ASSIST,
    OPERATOR_ONLY,
    Issue,
    now_iso,
)
from dev.findings_lib.plans import (
    ClaimRefused,
    plan_block,
    plan_defer,
    plan_hold,
    plan_lift,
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


def release_before_hold(issue: Issue, plans: list[list[str]]) -> list[list[str]]:
    """``plans`` with the release of ``issue``'s claim put before the label edit that ends them.

    `reap` skips held issues, so a claim left on one would never be cleared. The release follows
    the hold comment: were it first, a failed comment would leave the issue neither claimed nor
    held, and `next` would offer it.

    Args:
        issue: the issue as loaded. One that already carries a hold gets ``plans`` back unchanged.
        plans: what `plan_hold` or `plan_lift` returned for it.
    """
    if issue.hold is not None:
        return plans
    release = plan_release_held(issue, when=now_iso(), reason="held for the operator")
    return [*plans[:-1], *release, plans[-1]]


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


def _run_hold(
    args: argparse.Namespace,
    tools: FindingsTools,
    plan: Callable[[Issue], list[list[str]]],
    done: str,
) -> int:
    """Loads issue ``args.number``, runs ``plan`` on it, and releases a claim on a newly held one.

    Returns:
        3 if ``plan`` refuses the issue; 0 otherwise.
    """
    issue = _load_issue(args.number, tools)
    try:
        plans = release_before_hold(issue, plan(issue))
    except ClaimRefused as exc:
        print(f"#{args.number} refused: {exc.reason}", file=sys.stderr)
        return 3
    run(plans, args.dry_run, tools)
    print(f"#{args.number} {done}")
    return 0


def cmd_assist(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``assist`` subcommand: holds an issue on one operator ask, or lifts that.

    Returns:
        3 if the issue is closed, carries `operator-only`, or ``--done`` finds no
        `operator-assist` label; 0 otherwise.
    """
    if args.done is not None:
        return _run_hold(
            args,
            tools,
            lambda i: plan_lift(i, OPERATOR_ASSIST, answer=args.done),
            "operator-assist lifted",
        )
    return _run_hold(
        args,
        tools,
        lambda i: plan_hold(i, OPERATOR_ASSIST, ask=args.ask),
        "held: operator-assist",
    )


def cmd_reserve(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Handles the ``reserve`` subcommand: holds an issue for the operator alone, or lifts that.

    Returns:
        3 if the issue is closed, already `operator-only`, or ``--clear`` finds no label;
        0 otherwise.
    """
    if args.clear:
        return _run_hold(
            args, tools, lambda i: plan_lift(i, OPERATOR_ONLY), "operator-only lifted"
        )
    return _run_hold(
        args, tools, lambda i: plan_hold(i, OPERATOR_ONLY), "held: operator-only"
    )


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


def _assist_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument(
        "--ask",
        metavar="TEXT",
        help="the one step the operator owes: an exact command, a check, or a yes/no "
        "question. `next --asks` lists it",
    )
    what.add_argument(
        "--done",
        metavar="ANSWER",
        help="the operator's answer, verbatim; posts it and lifts `operator-assist`",
    )


ASSIST = Subcommand(
    name="assist",
    help="hold an issue on one operator step (`operator-assist`), or lift that once answered",
    example=example_command(
        'assist 1234 --ask "Run on daniel-box: sudo k3s etcd-snapshot delete <name>"'
    ),
    run=cmd_assist,
    arguments=_assist_arguments,
)


def _reserve_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("number", type=int)
    parser.add_argument(
        "--clear", action="store_true", help="lift `operator-only`; the operator's step"
    )


RESERVE = Subcommand(
    name="reserve",
    help="hold an issue for the operator alone (`operator-only`), releasing any claim, or lift that",
    example=example_command("reserve 1234"),
    run=cmd_reserve,
    arguments=_reserve_arguments,
)
