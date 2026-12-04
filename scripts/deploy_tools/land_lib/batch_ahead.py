"""The `next` grant's run: a waiting draft starts its batch before the turn frees.

One waiting draft at a time holds the `next` grant (`start_ahead`). Under it the draft stacks
its own batch on the commit the turn's holder publishes and opens the batch's pull request, so
its run overlaps the holder's run (`next_grant.py`). The run is left in `ln.ahead_run`. Once
the landing holds the turn, `_kept` keeps that run while master's tip holds the tree it was
stacked on, and `_discard_ahead` deletes it otherwise. `batch.forming` calls all three.

A draft whose head does not merge onto the holder's commit records that conflict beside the
line, so a younger draft may take the grant past it, and `refuse_conflict` ends its landing
`merge-conflict` before its turn once master holds that commit's tree.
"""

from collections.abc import Callable
from dataclasses import replace

from deploy_tools.land_lib import batch_github as hub
from deploy_tools.land_lib import classify, gh_read, next_grant, slots, turn
from deploy_tools.land_lib.batch_members import choose
from deploy_tools.land_lib.batch_stack import (
    _TURN_LOST,
    Run,
    _named,
    _open,
    _test,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Drop,
    Fact,
    FailedStart,
    Grant,
    Keep,
    Kind,
    Next,
    NextRule,
    Place,
    QueueState,
    Read,
    ReadKind,
    Withheld,
)
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import Verdict, say


def _start(ln: Landing, head: str, tip: next_grant.Tip) -> tuple[Run | None, str]:
    """Start this landing's batch on the holder's `tip`.

    The landing does not hold the turn. It checks its own draft and each member as a holder
    does before a run, and a rule that bars one starts no run for it.

    Returns:
        The run, or None when none was started; and the tree of `tip` when `head` does not
        merge onto it, else "". A start that failed for any other reason names no tree.
    """
    pr = ln.opts.pr
    run, conflict_tree = None, ""
    try:
        why = slots.bar_member(ln, head)
        if why:
            say(f"starting no run for PR #{pr} before its turn: {why}")
            return None, ""
        on_tree = hub.tree_of(ln, tip.sha)
        run = _open(ln, head, tip.sha, choose(ln, head, tip.prs), tip.prs)
        if run:
            run.on, run.on_tree = tip.sha, on_tree
        else:
            conflict_tree = on_tree
    except Exception as exc:
        # DECIDED: a batch never fails the landing that forms it.
        say(f"could not start PR #{pr}'s run before its turn ({exc!r})")
    if run is None:
        hub.drop_branch(ln, f"queue/{pr}", may_be_gone=True)
        return None, conflict_tree
    numbers = [pr, *(member.ln.opts.pr for member in run.members)]
    say(
        f"holding the next grant: started the run of {_named(numbers)} before the turn, "
        f"stacked on {tip.sha[:8]}, which holds {_named(tip.prs)}"
    )
    return run, ""


def _withheld(grants: list[Grant], queue: QueueState) -> str:
    """Why `schedule` withholds the `next` grant, completing "no next grant: "; else ""."""
    match grants:
        case [Withheld(rule=NextRule.NO_TIP)] if queue.ahead_red:
            return "the landing that holds the turn published that its batch is red"
        case [Withheld(rule=NextRule.NO_TIP)]:
            return "the landing that holds the turn published no commit to stack on"
        case [Withheld(rule=NextRule.IN_BATCH)]:
            return "the landing that holds the turn tests this PR in its batch"
        case [Withheld(rule=NextRule.OLDER_TICKET, before=Place(pr=pr))]:
            return f"PR #{pr} asked for the turn first"
        case [Withheld(rule=NextRule.LANDS_ALONE)] if queue.me.kind is Kind.SERIAL:
            return "a serial PR lands alone"
        case [Withheld(rule=NextRule.LANDS_ALONE)]:
            return "its files could not be read, so it lands alone"
        case [Withheld(rule=NextRule.JOB_CAP)]:
            return (
                f"{queue.jobs} CI jobs are in flight, and a run's peak of "
                f"{queue_machine.RUN_PEAK_JOBS} would pass the cap of "
                f"{queue_machine.JOB_CAP}"
            )
        case [Withheld(rule=NextRule.CONFLICTS)]:
            return (
                f"its head does not merge onto {queue.tip[:8]}, the batch of "
                f"{_named(queue.ahead or ())}; a younger draft may take the grant, and "
                "once that batch merges this landing ends merge-conflict before its turn"
            )
        case [Withheld(rule=NextRule.START_FAILED)]:
            return (
                f"its run did not start on {queue.tip[:8]} in {queue_machine.START_TRIES} "
                "tries; it waits for another commit from the turn's holder or a new head"
            )
    return ""


def start_ahead(
    ln: Landing, me: Place, others: tuple[Place, ...]
) -> tuple[Callable[[], None] | None, str]:
    """Ask for the `next` grant, or keep it, and under it start this landing's batch early.

    `turn._wait` calls this on each poll that leaves a draft waiting.
    `queue_machine.schedule` decides, and this reads each fact it asks for. A read that
    fails grants nothing and keeps what the landing holds. The run it starts is left in
    `ln.ahead_run` for `_kept`. While the landing holds the grant with a run, each call
    reads the holder's tip again. When `schedule` drops the run, this cancels it, gives the
    grant up (`_drop_ahead`) and asks for the grant again in the same call. A grant under
    which no run starts is given up in the same call, and the failure is counted
    (`ln.next_failed_start`). `schedule` withholds the grant once starts on one holder
    commit and draft head have failed `queue_machine.START_TRIES` times in a row, or once,
    when the head does not merge onto that commit. That conflict is also written beside the
    line, where the drafts behind this one read it.

    Args:
        me: This landing's place, with its draft's head and its ticket.
        others: The other fresh places, as the landing's stand read them.

    Returns:
        The call that gives the grant up, or None while the landing is not granted; and why
        the landing holds no grant, in words that complete "no next grant: ", or "".
    """
    run_on = ln.ahead_run.on if ln.ahead_run else ""
    queue = QueueState(
        me, Asks.NEXT, others, run_on=run_on, failed_start=ln.next_failed_start
    )
    tip = None
    try:
        while True:
            grants = queue_machine.schedule(queue)
            if grants == [Read(Fact.AHEAD)]:
                tip = next_grant.read(turn.line_of(ln))
                queue = replace(
                    queue,
                    ahead=tip.prs if tip else (),
                    tip=tip.sha if tip else "",
                    ahead_red=bool(tip and tip.red),
                )
            elif grants == [Drop()] and tip:
                _drop_ahead(ln, tip)
                queue = replace(queue, run_on="")
            elif grants == [ReadKind(queue.me)]:
                kind, _ = slots.kind_of(ln, me.head)
                queue = replace(queue, me=replace(queue.me, kind=kind))
            elif grants == [Read(Fact.JOBS)] and tip:
                jobs = next_grant.jobs_in_flight(ln, turn.line_of(ln), tip)
                queue = replace(queue, jobs=jobs)
            else:
                break
        if ln.give_up_next or tip is None or grants != [Next()]:
            return ln.give_up_next, _withheld(grants, queue)
        release = slots.lock_of(ln)([next_grant.LOCK_NAME], 1)
    except (OSError, KeyError, *hub.GH_FAILED) as exc:
        return ln.give_up_next, f"a read the grant needs failed ({exc})"
    if not release:
        return None, "another landing holds the next grant"
    ln.ahead_run, conflict_tree = _start(ln, me.head, tip)
    if ln.ahead_run:
        return release, ""
    release()
    ln.next_failed_start = FailedStart.after(
        ln.next_failed_start, tip.sha, me.head, conflict_tree
    )
    if conflict_tree:
        _record_conflict(ln, me.head, tip.sha)
    held = queue_machine.schedule(replace(queue, failed_start=ln.next_failed_start))
    return None, _withheld(held, queue) or "its run did not start; it asks again"


def _record_conflict(ln: Landing, head: str, tip: str) -> None:
    """Write beside the line that `head` does not merge onto the holder's commit `tip`.

    A line that cannot be written is said: the drafts behind this one then wait behind it.
    """
    try:
        turn.line_of(ln)("conflict", ln.opts.pr, head, tip)
    except (OSError, ValueError) as exc:
        say(f"could not write PR #{ln.opts.pr}'s conflict beside the line ({exc})")


def refuse_conflict(ln: Landing, head: str) -> None:
    """End this landing `merge-conflict` before its turn, when master holds the conflict.

    `turn._wait` calls this before each try of the turn, and `batch.forming` once more as the
    turn's first step, before the branch update. A draft whose head did not merge
    onto the holder's commit under the `next` grant would end so in its turn, at the branch
    update, once master's tip holds that commit's tree. This reads master's tree only while
    such a conflict stands for `head`, and confirms it with a merge onto master's tip, so a
    failed read, a tree that differs, or a head that merges lets the landing take its turn.
    The conflict is settled once master holds that tree, whatever the merge says.

    Raises:
        Outcome: `merge-conflict`, when `head` does not merge onto master's tip.
    """
    failed = ln.next_failed_start
    if not (failed and failed.conflict_tree and failed.head == head):
        return
    pr = ln.opts.pr
    try:
        base, tree = hub.master_tree(ln)
    except (*hub.GH_FAILED, gh_read.GhReadFailed) as exc:
        say(f"could not read {BRANCH}'s tree for PR #{pr}'s conflict ({exc})")
        return
    if tree != failed.conflict_tree:
        return
    ln.next_failed_start = None
    if hub.merges_onto(ln, f"queue/{pr}-{BRANCH}", base, head):
        return
    ln.die(
        f"PR #{pr}'s head does not merge onto {failed.tip[:8]}, whose tree {BRANCH} now "
        f"holds — rebase it onto origin/{BRANCH}, push, then re-run this",
        1,
        Verdict.MERGE_CONFLICT,
    )


def _drop_ahead(ln: Landing, tip: next_grant.Tip) -> None:
    """Cancel the run this landing started under the `next` grant, and give the grant up.

    Args:
        tip: What the turn's holder published in place of the commit the run was stacked
            on: `next_grant.RED`, or another commit.
    """
    run: Run = ln.ahead_run
    if tip.red:
        why = f"the batch it was stacked on, {run.on[:8]}, is red"
    else:
        why = f"the landing that holds the turn tests {tip.sha[:8]}, not {run.on[:8]}"
    say(
        f"the run PR #{ln.opts.pr} started before its turn stands for nothing: {why}; "
        "cancelling the run and giving the next grant up"
    )
    try:
        _discard_ahead(ln, cancel=True)
    except Exception as exc:
        # DECIDED: a batch never fails the landing that forms it.
        say(f"could not cancel PR #{ln.opts.pr}'s run before its turn ({exc!r})")
    release, ln.give_up_next = ln.give_up_next, None
    if release:
        release()


def _discard_ahead(ln: Landing, *, cancel: bool) -> None:
    """Delete the branch of the run this landing started under the `next` grant, if any.

    Deleting the branch closes the run's pull request, which leaves its CI runs going.

    Args:
        cancel: Whether to cancel those CI runs first. Only a caller that drops the run
            passes True. A kept run's gate job can still be queued when `await_ci` reads
            the run green, and that job writes the members' tested-tree records.
    """
    run, ln.ahead_run = ln.ahead_run, None
    if not run:
        return
    try:
        if cancel:
            hub.cancel_runs(ln, run.tip)
    finally:
        hub.drop_branch(ln, run.branch, may_be_gone=True)


def _kept(ln: Landing, head: str) -> int | None:
    """Settle the run this landing started under the `next` grant, now that it holds the turn.

    `queue_machine.schedule` keeps the run only while master's tip holds the tree the run
    was stacked on: every PR of the batch ahead has merged and nothing else has. The batch
    then merges on that master commit, as one stacked on it would. A run with members is
    dropped when the landing's code lags master, which the batch ahead may have moved:
    `batch_members.choose` then hands the turn to a fresh checkout, as for any batch. Every
    exit before `_test` starts, an exception included, drops the run and cancels its CI
    runs. Once `_test` has started, the run's CI runs are never cancelled.

    Returns:
        The seconds the landing waited on the run in its turn, or None when it started no
        run or the run does not stand, and the landing stacks its batch again.
    """
    run: Run | None = ln.ahead_run
    if run is None:
        return None
    pr = ln.opts.pr
    queue = QueueState(Place(pr, head), Asks.MEMBERS, stacked_on=run.on_tree)
    base = ""
    tested = False
    try:
        try:
            while (grants := queue_machine.schedule(queue)) == [Read(Fact.MASTER)]:
                base, tree = hub.master_tree(ln)
                queue = replace(queue, master=tree)
            why = ""
            if grants != [Keep()]:
                why = f"{BRANCH} does not hold the tree it was stacked on"
            elif not ln.holds_turn():
                why = _TURN_LOST
            elif run.members:
                why = classify.code_lags_master(ln)
            if why:
                say(
                    f"the run PR #{pr} started before its turn stands for nothing: {why}; "
                    "cancelling the run, and the batch is stacked again"
                )
                return None
            say(
                f"{BRANCH} holds the tree PR #{pr}'s run was stacked on; keeping the run"
            )
            tested = True
            _test(ln, run, base, head)
        finally:
            _discard_ahead(ln, cancel=not tested)
    except (*hub.GH_FAILED, gh_read.GhReadFailed) as exc:
        say(f"could not keep the run PR #{pr} started before its turn ({exc})")
        return run.waited if base else None
    return run.waited
