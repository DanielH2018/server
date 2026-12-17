"""The four claim subcommands: `claim`, `release`, `claims` and `reap`.

These four belong together because they are the only handlers that read the WORKTREES, and
each takes a different position on what a FAILED read means. `reap` refuses outright, because it writes on that read and must
not treat an error as "every worktree is gone". `claims` renders anyway and says on stderr
that the verdict is a guess. `claim` warns and proceeds — its stale-at-birth guard is
advisory, and a stale claim already sitting on an issue is left standing rather than reaped
on a guess. Keeping the four in one file keeps those three positions readable against each
other.

The layering is the same as elsewhere in this package: `findings_lib/claim.py` decides whether a
claim is live, `findings_lib/plans.py` turns a decision into gh argv, `findings_lib/gh_calls.py` runs them,
and this file is the CLI over the three.
"""

import argparse
import functools
import json
import sys


# DECIDED: imported as `dev.findings_lib.<leaf>`, never as bare siblings — see the marker in findings.py.
from lib.exit_codes import FINDINGS_BAD_ARGS
from lib.progress import count_line
from dev.findings_lib.claim import (
    PEER_UNREADABLE,
    another_claim_blocks,
    branch_is_held,
    claim_is_live,
    claim_states,
    stale_holder,
)
from dev.findings_lib.gh_calls import _load_issue, load_issues, open_pr_heads, run
from dev.findings_lib.issue_model import now_iso, today_utc
from dev.findings_lib.milestone import branch_of, open_numbers, reservations
from dev.findings_lib.plans import (
    ClaimRefused,
    bars_claim,
    plan_claim,
    plan_release,
)
from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.cli import Subcommand, example_command, worktree_name
from dev.fanout_lib.target import SERVER


def cmd_claim(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Claims one or more issues for a worktree, reaping a stale claim that blocks one.

    Takes every issue it can and refuses the rest, rather than refusing the whole batch on
    one bad issue: a fan-out claims several issues at once, and losing four good claims
    because the fifth is held for the operator would mean re-running and re-reading everything.

    REAP-THEN-CLAIM. `next` offers an issue whose claim is stale — deliberately, since that
    is what `reap` exists to clear — but `plan_claim` refused ANY claim, live or not. So a
    session did what `next` told it to and got exit 3 with no route forward, and nothing in
    the repo invoked `reap` to clear the claim. A stale claim is released here, under the
    reason `reap` would have given, and the claim proceeds.

    STALE AT BIRTH. One guard covers both, because both are the same question asked of the
    same value: would the claim this command is about to write read as stale the moment it
    lands? `claim_is_live` answers it whole — a `--worktree` naming no branch at all ("no
    worktree — the claim names a branch nothing has checked out", which is what `claim 1132
    --worktree issue-1132` gets when the branch is `worktree-issue-1132`), and a `--worktree`
    naming a real branch whose state is REMOVABLE (`master`, or a resumed orchestrator that
    came back without the lock its claims leaned on) and that no live process works in. A
    desktop-app session's unlocked tree passes, because the session itself works in it. Both end the same way: `next` re-offers
    the issue and `reap` releases it while the session is still working it, which is the
    exact double-assignment the protocol exists to prevent. Two guards with two exit codes
    would be worse than the bug, so there is one, and it exits 3 like every other "nothing
    was written" refusal. `--force` is the way past it, because the resumed orchestrator is a
    legitimate case and a one-way door is not acceptable here.

    Returns 0 when every issue was taken, 3 when any was refused.
    """
    facts = tools.worktree_facts()
    trees, dirty, merged, ok = facts
    if ok:
        live, why = claim_is_live(args.worktree, trees, dirty, merged, tools.tree_held)
        if not live and not args.force:
            sys.stderr.write(
                f"claim: `{args.worktree}` would be stale at birth — {why}\n"
                "`next` would re-offer these issues and `reap` would release them while "
                "you work them. Pass --force to claim anyway.\n"
            )
            return 3
    else:
        # Advisory, so it fails OPEN — the opposite direction from `cmd_reap`, and for the
        # opposite reason. Reap WRITES on a bad read; this only declines to warn, and a
        # transient git error must not stop a session claiming work at all. One warning per
        # batch, covering both things the read would have decided: whether THIS claim reads
        # stale, and whether a stale claim already on an issue can be reaped out of the way.
        sys.stderr.write(
            "warning: worktree read failed; not checking whether this claim reads stale, "
            "and a stale claim will refuse rather than reap\n"
        )
    # Read once for the batch. None for a branch that never ran `milestone start`.
    milestone = tools.attach_milestone(
        args.worktree, tools.owner_name, dry_run=args.dry_run
    )
    # One batch read on the first stale claim: one ssh per issue trips `ufw limit ssh` on the sixth
    # in 30s.
    batch_holds = functools.cache(lambda: tools.batch_holds(args.numbers))
    peer_trees = functools.cache(tools.peer_trees)
    open_now = functools.cache(
        lambda: open_numbers(tools.owner_name, gh_json=tools.gh_json)
    )
    closed_by_prs = functools.cache(lambda: open_pr_heads(tools))
    refused = False
    for number in args.numbers:
        issue = _load_issue(number, tools)
        reserved_by = reservations(
            [issue], tools.owner_name, branch=args.worktree, gh_json=tools.gh_json
        ).get(number)
        barred = reserved_by is not None and bars_claim(reserved_by, args.launched_by)
        # A stale claim on a reserved issue stands: reaping it would free nothing here.
        if another_claim_blocks(issue, args.worktree) and not barred:
            # Fail-safe like `cmd_reap`: a transient git error must not read as every worktree gone.
            stale = (
                stale_holder(
                    issue,
                    trees,
                    dirty,
                    merged,
                    lambda _n: batch_holds(),
                    peer_trees,
                    tools.tree_held,
                )
                if ok
                else None
            )
            if stale:
                holder, why = stale
                run(
                    plan_release(
                        issue,
                        worktree=holder,
                        when=now_iso(),
                        reason=f"reaped by `{args.worktree}`: {why}",
                    ),
                    args.dry_run,
                    tools,
                )
                print(f"#{number} reaped stale claim by `{holder}` — {why}")
                if args.dry_run:
                    # The release was only printed, so a re-read still shows the old claim.
                    print(f"#{number} would be claimed by `{args.worktree}`")
                    continue
                # Re-read so `plan_claim` sees the release comment just posted.
                issue = _load_issue(number, tools)
        try:
            plans = plan_claim(
                issue,
                worktree=args.worktree,
                session=args.session,
                when=now_iso(),
                today=today_utc(),
                # Only an issue in a milestone no branch owns spends the read.
                open_milestones=(
                    open_now()
                    if issue.milestone is not None
                    and branch_of(issue.milestone) is None
                    else frozenset()
                ),
                milestone=milestone,
                reserved_by=reserved_by,
                launched_by=args.launched_by,
                # Only a claim this worktree does not already hold spends the read.
                closing_heads=(
                    closed_by_prs().get(number, frozenset())
                    if issue.holder != args.worktree
                    else frozenset()
                ),
                continues=args.continues,
            )
        except ClaimRefused as exc:
            print(f"#{number} refused: {exc.reason}", file=sys.stderr)
            refused = True
            continue
        already_mine = issue.holder == args.worktree
        if not plans:
            print(f"#{number} already claimed by `{args.worktree}`")
            continue
        if already_mine:
            run(plans, args.dry_run, tools)
            print(
                f"#{number} already claimed by `{args.worktree}`; "
                f"{'would file' if args.dry_run else 'filed'} it under `{milestone}`"
            )
            continue
        run(plans, args.dry_run, tools)
        if args.dry_run:
            print(f"#{number} would be claimed by `{args.worktree}`")
            continue
        # Read back: two sessions can both post a claim, and the first one holds it.
        winner = _load_issue(number, tools).holder
        if winner is None:
            # Not a race: no holder in the read-back means the read failed (bad trailer, or past
            # gh's 100-comment cap).
            print(
                f"#{number} claim posted, but the read-back found no claim at all — the "
                "trailer did not parse, or the comment is past gh's comment page cap"
            )
            refused = True
            continue
        if winner != args.worktree:
            print(f"#{number} lost the race to `{winner}`")
            refused = True
            continue
        print(f"#{number} claimed by `{args.worktree}`")
    return 3 if refused else 0


def cmd_release(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Releases this worktree's claim on one or more issues."""
    if bool(args.numbers) == args.all:
        sys.stderr.write("release: give issue numbers or --all, not both or neither\n")
        return FINDINGS_BAD_ARGS
    if args.all:
        pairs = [
            (i.number, i)
            for i in load_issues("open", tools)
            if i.holder == args.worktree
        ]
        if not pairs:
            print(f"release: `{args.worktree}` holds no open claims")
            return 0
    else:
        pairs = ((n, _load_issue(n, tools)) for n in args.numbers)
    refused = False
    for number, issue in pairs:
        try:
            plans = plan_release(
                issue, worktree=args.worktree, when=now_iso(), reason=args.reason
            )
        except ClaimRefused as exc:
            print(f"#{number} refused: {exc.reason}", file=sys.stderr)
            refused = True
            continue
        run(plans, args.dry_run, tools)
        verb = "would be released" if args.dry_run else "released"
        print(f"#{number} {verb} by `{args.worktree}`")
    return 3 if refused else 0


def cmd_claims(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Prints the stale claims and a count of the live ones; `--all` lists every claim.

    `--worktree` narrows the rows to one orchestrator's own: the claims its branch holds, and
    those held by the batch branches its `fanout.py place launch` runs started. A batch in
    this repo is claimed under the orchestrator's branch, so the branch alone covers it; a
    batch in another register is claimed under its own branch, which only the run manifest
    ties back to the orchestrator. The rows it drops are counted, never hidden silently:
    an empty filtered view must not read as "nothing is claimed anywhere". A `--worktree`
    view lists every claim it holds, live ones too: that is the set its caller gives back.
    """
    trees, dirty, merged, ok = tools.worktree_facts()
    if not ok:
        # `reap` refuses instead; a read can render, but must say staleness is a guess.
        sys.stderr.write("warning: worktree read failed; STALE below is unverified\n")
    states = claim_states(
        load_issues("open", tools),
        trees,
        dirty,
        merged,
        batch_holds=tools.batch_holds,
        peer_trees=tools.peer_trees,
        held_tree=tools.tree_held,
    )
    others = 0
    if args.worktree:
        mine = {args.worktree} | tools.launched_branches(
            args.worktree, tools.repo or SERVER
        )
        others = sum(s.worktree not in mine for s in states)
        states = [s for s in states if s.worktree in mine]
    # Under `--json` the note goes to stderr so the array stays the filtered rows alone.
    note = (
        f"{others} claim(s) held by other worktrees; `claims` without --worktree "
        "lists them"
        if others
        else ""
    )
    if args.json:
        print(json.dumps([vars(s) for s in states]))
        if note:
            sys.stderr.write(note + "\n")
        return 0
    if states:
        print(count_line("live" if s.live else "stale" for s in states))
    for s in states:
        if s.live and not (args.all or args.worktree):
            continue
        age = f"{s.age_days}d" if s.age_days is not None else "?"
        print(
            f"#{s.number:<5} {'live ' if s.live else 'STALE'} {age:>4} "
            f"{s.worktree:<40} {s.reason}"
        )
    if not states:
        print(
            f"no open claims held by `{args.worktree}` or the batches it launched"
            if args.worktree
            else "no open claims"
        )
    if note:
        print(note)
    return 0


def cmd_reap(args: argparse.Namespace, tools: FindingsTools) -> int:
    """Releases every stale claim, printing why each was judged stale."""
    trees, dirty, merged, ok = tools.worktree_facts()
    if not ok:
        # Must not read a git failure as "every worktree is gone" and release everything.
        print("reap: could not read git; refusing to release anything", file=sys.stderr)
        return 1
    issues = load_issues("open", tools)
    by_number = {i.number: i for i in issues}
    reaped = 0
    states = claim_states(
        issues,
        trees,
        dirty,
        merged,
        batch_holds=tools.batch_holds,
        peer_trees=tools.peer_trees,
        held_tree=tools.tree_held,
    )
    for s in states:
        if s.live:
            continue
        plans = plan_release(
            by_number[s.number],
            worktree=s.worktree,
            when=now_iso(),
            reason=f"reaped: {s.reason}",
        )
        run(plans, args.dry_run, tools)
        verb = "would be released" if args.dry_run else "released"
        print(f"#{s.number} {verb} — {s.reason}")
        reaped += 1
    # Stdout, not stderr: the weekly sweep's journal must show a lasting ssh failure.
    unread = [s.number for s in states if s.reason == PEER_UNREADABLE]
    if unread:
        print(
            f"reap: warning: the other host's worktrees could not be read; held "
            f"{len(unread)} claim(s) with no worktree here: "
            + " ".join(f"#{n}" for n in unread)
        )
    verb = "would be released" if args.dry_run else "released"
    print(f"reap: {reaped} stale claim(s) {verb}")
    # One ssh read for every milestone: `ufw limit ssh` rejects the sixth inside 30 seconds.
    peer_trees = functools.cache(tools.peer_trees)
    closed = tools.close_idle_milestones(
        tools.owner_name,
        lambda branch: branch_is_held(
            branch, trees, dirty, merged, peer_trees, tools.tree_held
        ),
        dry_run=args.dry_run,
    )
    verb = "would be closed" if args.dry_run else "closed"
    print(f"reap: {len(closed)} idle session milestone(s) {verb}")
    return 0


def _claim_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("numbers", nargs="+", type=int)
    parser.add_argument(
        "--worktree",
        required=True,
        type=worktree_name,
        help="the branch doing the work",
    )
    parser.add_argument(
        "--launched-by",
        type=worktree_name,
        help="the fan-out branch that launched --worktree; its own project milestone "
        "does not refuse the claim",
    )
    parser.add_argument(
        "--continues",
        type=worktree_name,
        help="the branch of the open PR this claim finishes; that PR closing the issue "
        "does not refuse the claim, and any other open PR that closes it still does",
    )
    parser.add_argument(
        "--session", help="the Claude session id, for the thread to read"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="claim even when --worktree names no branch, or one whose state makes the "
        "claim read stale the moment it lands",
    )


CLAIM = Subcommand(
    name="claim",
    help="claim issues for a worktree",
    example=example_command("claim 1234 1235 --worktree worktree-my-branch"),
    epilog="`claim` itself reaps a claim that `next` marks stale, so a refusal here means "
    "the claim is LIVE: find the other session before you take the issue. `claims` shows "
    "who holds what, and `reap` releases the claims whose worktree is gone. An issue "
    "in another branch's open project milestone is refused too: that project's branch "
    "claims it, a batch it launched claims it with --launched-by, or `milestone remove` "
    "takes it out of the backlog first.",
    run=cmd_claim,
    arguments=_claim_arguments,
)


def _release_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("numbers", nargs="*", type=int)
    parser.add_argument(
        "--all",
        action="store_true",
        help="release every open claim --worktree holds, in place of issue numbers",
    )
    parser.add_argument("--worktree", required=True, type=worktree_name)
    parser.add_argument("--reason", help="why, for the release comment")


RELEASE = Subcommand(
    name="release",
    help="release this worktree's claim",
    example=example_command("release 1234 --worktree worktree-my-branch"),
    run=cmd_release,
    arguments=_release_arguments,
)


def _claims_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", help="every claim, live or stale"
    )
    parser.add_argument(
        "--all", action="store_true", help="list the live claims too, one row each"
    )
    parser.add_argument(
        "--worktree",
        type=worktree_name,
        help="only the claims this branch holds, plus those held by the batch branches "
        "its `fanout.py place launch` runs started in this register",
    )


CLAIMS = Subcommand(
    name="claims",
    help="the stale claims and a count of the live ones",
    example=example_command("claims --worktree worktree-my-branch"),
    run=cmd_claims,
    arguments=_claims_arguments,
)


REAP = Subcommand(
    name="reap",
    help="release every stale claim",
    run=cmd_reap,
)
