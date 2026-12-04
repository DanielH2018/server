"""A landing batch: the drafts in the line, tested with the holder's own in one CI run.

A landing that takes the turn with a draft that has had no CI run would start that draft's
one run and hold the turn until it ends, while every landing behind it waits. `form` gives
the drafts in the line (`line.py`) that same run. It stacks their heads on the holder's own
on a `queue/<PR>` branch, opens the batch's pull request and waits for its run. That run's
gate records, on each head, the tree its squash merge makes (`scripts/dev/tested_tree.py`).

`land` then merges the holder's PR and each member's in the order they were stacked. Each
carries the `landing-batch` label when it is marked ready, so its own run asks whether the
head has that record and skips every other job. Each squash merge makes the tree the batch
tested, so master's run for it skips too (`docs/deploy/ci/ci-throughput.md`, slice B3).

The stack is built on GitHub, one `merges` call a head (`batch_github.py`), so the landing
pushes nothing and the same code serves both hosts. A merge commit there has two parents and
a squash merge has one, and both make the same tree.

`batch_members.py` says what a member is and chooses the members. A member merges under its
PR's title, whatever `--subject` its own landing was given.

A run can start before the turn. The landing that holds the turn publishes the commit its
run tests beside the line (`next_grant.py`): its batch's tip, or its own PR's head once
master's tip is that head's ancestor (`stale_base.update_for_run`). One waiting draft at a
time holds the `next` grant (`start_ahead`), stacks its own batch on that commit and opens
its pull request, so its run overlaps the holder's run and merges. It merges nothing under the grant. While it waits,
it reads the holder's record on each poll. A record that reads `next_grant.RED` or names
another commit means the batch ahead never reaches master. The holder writes `RED` when its
batch turns red, and replaces it with its own head when it publishes the commit its own run
tests. The landing then cancels its run, drops the branch and gives the grant up
(`_drop_ahead`). A record that names no commit keeps the run, because a holder writes none
when it gives the turn up after its merges. Once it holds
the turn, `queue_machine.schedule` keeps that run only while master's tip holds the tree the run
was stacked on, which is so once every PR of the batch ahead has merged and nothing else
has (`_kept`). The batch then merges on that master commit as any batch does. Otherwise the
run stands for nothing: a red batch ahead, a member of it that did not merge and a merge
from outside the turn each leave master with another tree, and the landing cancels the run
and stacks its batch again on the master of its turn. A landing that goes on without the
turn cancels the run too. A kept run is never cancelled: its gate job can still be queued
when its run reads green, and that job writes the members' tested-tree records.

What the label must never do. A labelled run on a head that carries a record skips every
job, and it compares no tree. So a PR is labelled only by the landing that is about to merge
it, only at the head the batch stacked, and only while master is the commit that head was
stacked on (`stale_base.batch_tested`). A PR that was labelled and marked ready and then did
not merge gets a full run before anything else lands it (`batch_github.full_run`).

`LAND_BATCH=0` turns batches off for one landing. Such a landing forms none, and it can
still be a member of another landing's batch.

A batch never makes a landing fail. A batch that cannot be formed and a member that cannot
merge each leave the PRs concerned to land alone, as they would have without the batch. The
holder's own landing goes on with its own PR either way.

A batch whose run is not green splits in two: the holder's PR and its members. The holder
forms no second batch, so its next run tests its PR alone, and that run says which side
holds the red PR (`_settle`). Until it does, each member's place reads `split`, so no
other holder stacks it. When the run is red, the red PR was the holder's own, and the
members go back to the line for the next holder to stack. Otherwise the red PR is among the
members, or the run's verdict was never read, and each member lands alone. The split costs
no run the members landing alone would not: the holder's own run happens either way. A
member goes back to the line only behind a holder whose own run is red, so a red member is
stacked again only while every holder it is stacked behind is red too.

A member's gh read that GitHub refuses for its rate waits out the limit with the holder's turn
given back (`Landing.without_turn`), so no landing behind the holder waits through it. Master
may move during that wait, so the batch ends with it. While the batch forms, the holder forms
none and lands its PR alone. While it merges, that member and the ones after it land alone.
The holder's own rate-limit wait keeps the batch, because the holder reads master again after
it, unless the holder could not take the turn back. The batch then ends the same way.
A member reads the holder's turn just before its merge (`Landing.turn_lost`). When the ssh
session that held it has ended, the member gives the turn back the same way, and it and the
members after it land alone.

A holder whose landing code is older than master's forms its batch from master's code: it hands
the turn to a landing of its PR from a fresh checkout (`turn.HandOver`), which forms the batch.
When the turn cannot be handed over, the holder lands its PR alone.

The time a batch takes. Its run counts in the holder's merge wait, which still ends inside
two merge budgets. The members' merges come out of what that wait left of those two budgets,
up to `batch_members.MEMBER_TIMEOUT_S` each, so a batch adds nothing to what `LAND_DEADLINE` counts. A
member that would not fit lands alone.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial


from deploy_tools.land_lib import batch_github as hub
from deploy_tools.land_lib import (
    classify,
    gh_read,
    line,
    merge,
    next_grant,
    slots,
    stale_base,
    turn,
)
from deploy_tools.land_lib.batch_members import (
    CONFLICTS_WITH_MASTER,
    MEMBER_TIMEOUT_S,
    Member,
    TurnGivenBack,
    answer,
    choose,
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
from deploy_tools.land_lib.outcome import Outcome, Verdict, say
from deploy_tools.land_lib.core.landing_state import State
from lib.progress import OnChange


@dataclass
class Run:
    """A batch's CI run: the branch it tests, and the wait on it so far.

    Attributes:
        tip: The branch's tip, which the run tests.
        members: The drafts the branch stacks behind the holder's own.
        started: When the landing opened the batch's pull request, which starts the run, in
            epoch seconds.
        on: For a run started under the `next` grant, the commit the branch was created
            on. "" for a run stacked on master's tip.
        on_tree: The tree of `on`, or "".
        waited: The seconds the holder has waited on the run inside its turn.
    """

    branch: str
    tip: str
    members: list[Member]
    started: float
    on: str = ""
    on_tree: str = ""
    waited: int = 0


# Why a holder stops its batch once its own rate-limit wait could not take the turn back.
_TURN_LOST = "this landing could not take the landing turn back after a rate-limit wait"


def _named(numbers: Sequence[str]) -> str:
    return " ".join(f"#{number}" for number in numbers)


def members_line(numbers: Sequence[str]) -> str:
    """The line of the batch PR's body that names its PRs, as the batch's gate reads it."""
    return f"Members: {_named(numbers)}"


def stacked_on_line(numbers: Sequence[str]) -> str:
    """The line of the batch PR's body that names the PRs of the batch it is stacked on."""
    return f"Stacked on: {_named(numbers)}"


def _stack(
    ln: Landing,
    branch: str,
    base: str,
    head: str,
    members: list[Member],
    on_master: bool,
) -> str:
    """Build `branch`: the commit `base`, then `head`, then each member that merges.

    A member that conflicts with the PRs before it is removed from `members` and said.

    Args:
        on_master: Whether `base` is master's tip. A member that does not merge onto it by
            itself then conflicts with master, and its place is answered `conflict`.

    Returns:
        The branch's tip, or "" when the holder's own head does not merge.
    """
    # An earlier landing of this PR may have left its branch behind.
    hub.drop_branch(ln, branch, may_be_gone=True)
    hub.api(ln, "POST", "git/refs", f"ref=refs/heads/{branch}", f"sha={base}")
    tip = hub.merge_into(ln, branch, head, ln.direct_merge_subject)
    if not tip:
        return ""
    for member in list(members):
        merged = hub.merge_into(ln, branch, member.head, member.ln.direct_merge_subject)
        if merged:
            tip = merged
            continue
        members.remove(member)
        pr = member.ln.opts.pr
        if not on_master or hub.merges_onto(ln, f"{branch}-{pr}", base, member.head):
            say(
                f"leaving PR #{pr} out of the batch: it does not merge onto the PRs "
                "stacked before it"
            )
        else:
            say(f"leaving PR #{pr} out of the batch: {CONFLICTS_WITH_MASTER}")
            answer(ln, member, line.Answer(line.CONFLICT))
    return tip


def _open(
    ln: Landing,
    head: str,
    base: str,
    members: list[Member],
    ahead: tuple[str, ...] = (),
) -> Run | None:
    """Stack `head` and `members` on the commit `base`, and open the batch's pull request.

    The pull request starts the batch's run. Its body names the PRs of the batch `ahead`,
    whose tip `base` then is, so the run's gate can stack them first
    (`scripts/dev/tested_tree.py`).

    Returns:
        The run, or None when nothing was opened: the landing's own head does not merge
        onto `base`, or no member is left and `base` is master's tip, where the PR's own
        run tests the same tree.
    """
    pr = ln.opts.pr
    branch = f"queue/{pr}"
    tip = _stack(ln, branch, base, head, members, on_master=not ahead)
    if not tip:
        onto = f"the batch of {_named(ahead)}" if ahead else BRANCH
        say(f"no batch: PR #{pr}'s own head does not merge onto {onto}")
    if not tip or not (members or ahead):
        return None
    numbers = [pr, *(member.ln.opts.pr for member in members)]
    body = (
        f"The landing of #{pr} tests these pull requests in one CI run, stacked in this "
        "order. Each one is then squash-merged by itself, once that landing holds the "
        "landing turn, and this pull request is closed unmerged.\n\n"
        f"{members_line(numbers)}\n"
    )
    if ahead:
        body += f"{stacked_on_line(ahead)}\n"
    hub.api(
        ln,
        "POST",
        "pulls",
        f"title=Landing batch: {_named(numbers)}",
        f"head={branch}",
        f"base={BRANCH}",
        f"body={body}",
        jq="{number}",
    )
    return Run(branch, tip, members, ln.tools.now())


def _test(ln: Landing, run: Run, base: str, head: str) -> None:
    """Wait for `run` in the turn, and settle the batch by its verdict.

    The landing publishes the run's tip first, so the landing that holds the `next` grant
    can stack on it. On a green run the landing's `tested_on` and `tested_head` name the
    master commit `base` and the head the batch stacked, its `batch` holds the members, and
    its own PR carries the label for the run its ready flip starts. A run that is not green
    splits the batch.
    """
    pr = ln.opts.pr
    numbers = [pr, *(member.ln.opts.pr for member in run.members)]
    the_line = turn.line_of(ln)
    next_grant.publish(ln, the_line, next_grant.Tip(run.tip, tuple(numbers)))
    say(f"testing {_named(numbers)} in one run, stacked on {base[:8]} as {run.branch}")
    ln.ledger.batch = len(numbers)
    ln.transitions.enter(State.TESTING)
    run.waited, why = hub.await_run(ln, run.tip)
    if why:
        next_grant.publish(ln, the_line, next_grant.RED)
        say(
            f"the batch is not green: {why}; PR #{pr}'s own run says whether "
            "the red PR is its own or one of the others"
        )
        ln.transitions.enter(State.SPLIT)
        ln.lands_alone, ln.split_members = True, run.members
        for member in run.members:
            answer(ln, member, line.Answer(line.SPLIT))
        return
    hub.label(ln, pr)
    ln.tested_on, ln.tested_head, ln.batch = base, head, run.members
    ln.batch_started = run.started
    say(
        f"the batch is green after {run.waited}s; merging {_named(numbers)} in that order"
    )


def form(ln: Landing, head: str) -> int:
    """Test the drafts in the line with this landing's own draft, in one CI run.

    The caller holds the landing turn, and `head` is the head of its draft, which has had no
    CI run. `_test` says what a green run leaves on the landing.

    Returns:
        The seconds the batch's run took; 0 when no run was started.
    """
    pr = ln.opts.pr
    ln.ledger.batch = 1
    try:
        members = choose(ln, head)
    except TurnGivenBack as exc:
        say(f"no batch: {exc.error}; PR #{pr} lands alone")
        return 0
    if not members:
        return 0
    run = None
    try:
        try:
            base = hub.master_tip(ln)
            if not ln.holds_turn():
                say(f"no batch: {_TURN_LOST}; PR #{pr} lands alone")
                return 0
            run = _open(ln, head, base, members)
            if run:
                _test(ln, run, base, head)
        finally:
            hub.drop_branch(ln, f"queue/{pr}", may_be_gone=True)
    except (*hub.GH_FAILED, gh_read.GhReadFailed) as exc:
        say(f"could not form a landing batch ({exc}); PR #{pr} lands alone")
    return run.waited if run else 0


def _start(ln: Landing, head: str, tip: next_grant.Tip) -> Run | None:
    """Start this landing's batch on the holder's `tip`; None when no run was started.

    The landing does not hold the turn. It checks its own draft and each member as a holder
    does before a run, and a rule that bars one starts no run for it.
    """
    pr = ln.opts.pr
    run = None
    try:
        why = slots.bar_member(ln, head)
        if why:
            say(f"starting no run for PR #{pr} before its turn: {why}")
            return None
        on_tree = hub.tree_of(ln, tip.sha)
        run = _open(ln, head, tip.sha, choose(ln, head, tip.prs), tip.prs)
        if run:
            run.on, run.on_tree = tip.sha, on_tree
    except Exception as exc:
        # DECIDED: a batch never fails the landing that forms it.
        say(f"could not start PR #{pr}'s run before its turn ({exc!r})")
    if run is None:
        hub.drop_branch(ln, f"queue/{pr}", may_be_gone=True)
        return None
    numbers = [pr, *(member.ln.opts.pr for member in run.members)]
    say(
        f"holding the next grant: started the run of {_named(numbers)} before the turn, "
        f"stacked on {tip.sha[:8]}, which holds {_named(tip.prs)}"
    )
    return run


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
    commit and draft head have failed `queue_machine.START_TRIES` times in a row.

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
    ln.ahead_run = _start(ln, me.head, tip)
    if ln.ahead_run:
        return release, ""
    release()
    ln.next_failed_start = FailedStart.after(ln.next_failed_start, tip.sha, me.head)
    held = queue_machine.schedule(replace(queue, failed_start=ln.next_failed_start))
    return None, _withheld(held, queue) or "its run did not start; it asks again"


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


def _settle(ln: Landing, own_red: bool) -> None:
    """Answer the members of this landing's batch that was not green, by its own run.

    Args:
        own_red: Whether this landing's PR ended with its own run red. The members' places
            then go back to no answer, and the next holder may stack them.
    """
    members, ln.split_members = ln.split_members, []
    if not members:
        return
    named = " ".join(f"#{member.ln.opts.pr}" for member in members)
    if own_red:
        say(f"PR #{ln.opts.pr}'s own run is red too, so {named} go back to the line")
    else:
        say(f"PR #{ln.opts.pr}'s own run was not red, so {named} each land alone")
    for member in members:
        answer(ln, member, line.Answer("" if own_red else line.ALONE))


def _merge_member(ln: Landing, member: Member, before: Landing) -> str:
    """Merge `member` behind `before`, whose PR just merged; "" on success, else why not.

    The member is labelled only once every check here has passed, and it gets a full run
    if it does not merge after that.
    """
    pr = member.ln.opts.pr
    labelled = False
    try:
        member.ln.tested_on = hub.merge_commit(before)
        if not ln.holds_turn():
            return _TURN_LOST
        if not member.ln.tested_on:
            return f"PR #{before.opts.pr}'s merge commit could not be read"
        if not any((p.pr, p.head) == (pr, member.head) for p in turn.waiting(ln)):
            return "its own landing left the line"
        head = member.ln.view("headRefOid").get("headRefOid") or ""
        if not stale_base.batch_tested(member.ln, head):
            return "the batch's run no longer stands for it"
        hub.label(ln, pr)
        labelled = True
        say(f"merging PR #{pr}, which the batch tested after #{before.opts.pr}")
        merge.await_merge(member.ln, lambda _draft: (True, 0))
        return ""
    except Outcome as exc:
        why = exc.error
    except (*hub.GH_FAILED, gh_read.GhReadFailed, OSError) as exc:
        why = str(exc)
    if labelled:
        hub.full_run(ln, pr)
    return why


def _merge_members(ln: Landing) -> None:
    """Merge each member the batch tested, in order, behind this landing's own merge."""
    if ln.batch and not ln.tested_on:
        say("the batch's run no longer stands, so its other PRs land alone")
        return
    # A member's wait takes twice `MEMBER_TIMEOUT_S` when its branch is updated, so merge a member
    # only while that much budget is left.
    left = 2 * ln.opts.merge_timeout - ln.merge_wait_s
    before = ln
    if ln.batch:
        ln.transitions.progress(0, len(ln.batch), "batch members merged")
    for merged, member in enumerate(ln.batch, 1):
        pr = member.ln.opts.pr
        if left < 2 * MEMBER_TIMEOUT_S:
            why = f"this landing's merge budgets have {max(left, 0)}s left"
        else:
            why = _merge_member(ln, member, before)
        if why:
            say(f"PR #{pr} is not merged ({why}); it and the PRs after it land alone")
            return
        tested_s = int(ln.tools.now() - ln.batch_started)
        answer(ln, member, line.Answer(line.MERGED, tested_s))
        ln.transitions.progress(merged, len(ln.batch), "batch members merged")
        left -= member.ln.merge_wait_s
        before = member.ln


def _say_withheld(why: str) -> None:
    if why:
        say(why)


def forming(ln: Landing, take_turn: merge.TakeTurn) -> merge.TakeTurn:
    """`take_turn`, forming the batch once the landing holds the turn for a draft.

    The batch is formed as soon as the landing takes the turn with a draft that has had no
    CI run, which is the one case `merge.await_merge` asks for the turn with a head. The
    seconds of the batch's run count as seconds in line.

    While that draft waits for the turn, the landing asks for the `next` grant
    (`start_ahead`), and says why it holds none each time that reason changes. Once it holds the turn it keeps the run it started under the grant, or
    forms its batch then (`_kept`), and a run it does not keep loses its branch and its CI
    runs.
    """

    def take(draft: str) -> tuple[bool, int]:
        batches = bool(draft) and ln.opts.batch and not ln.lands_alone
        withheld = OnChange(_say_withheld)

        def ask(
            me: Place, others: tuple[Place, ...]
        ) -> tuple[Callable[[], None] | None, str]:
            release, why = start_ahead(ln, me, others)
            why = why and f"no next grant: {why}"
            withheld(why)
            return release, why

        ln.start_ahead = ask if batches else None
        try:
            in_turn, waited = take_turn(draft)
        finally:
            # A later wait for the turn, after a step out of it, starts no run.
            ln.start_ahead = None
        try:
            if in_turn and draft:
                # The tip the last holder published is not this landing's.
                next_grant.publish(ln, turn.line_of(ln), None)
                # Before the draft's run, so a PR its merge would be refused spends no run.
                slots.refuse_before_run(ln, draft)
                # A rate-limit wait in those rules can end without the turn (`turn.held`).
                in_turn = ln.holds_turn()
            if in_turn and batches and not ln.lands_alone:
                try:
                    kept = _kept(ln, draft)
                    ln.batched_s = form(ln, draft) if kept is None else kept
                except turn.HandOver:
                    raise
                except Exception as exc:
                    # DECIDED: a batch never fails the landing that forms it.
                    say(
                        f"the landing batch failed ({exc!r}); PR #{ln.opts.pr} lands alone"
                    )
                    ln.tested_on, ln.batch = "", []
                in_turn = ln.holds_turn()
        finally:
            # `_kept` takes every run it settles, so a run left here was never kept.
            _discard_ahead(ln, cancel=True)
        return in_turn, waited + ln.batched_s

    ln.announce_run = partial(_announce, ln)
    return take


def _announce(ln: Landing, head: str) -> None:
    """Publish `head` as the commit this landing's own run tests, while it holds the turn.

    `head` is the PR's head once master's tip is its ancestor, by the turn's branch update
    or without one, so its tree is the tree master holds once the PR has merged.
    """
    if ln.holds_turn():
        tip = next_grant.Tip(head, (ln.opts.pr,))
        next_grant.publish(ln, turn.line_of(ln), tip)


def land(ln: Landing, take_turn: merge.TakeTurn) -> None:
    """Merge this landing's PR, and the members of the batch it formed, if it formed one."""
    own_red = False
    try:
        try:
            merge.await_merge(ln, forming(ln, take_turn))
        except Outcome as exc:
            own_red = exc.verdict == Verdict.PR_CI_RED
            if ln.tested_head:
                hub.full_run(ln, ln.opts.pr)
            raise
        finally:
            _settle(ln, own_red)
        try:
            _merge_members(ln)
        except Exception as exc:
            # DECIDED: the same. This landing's own PR has merged, and its deploy comes next.
            say(f"the landing batch ended early ({exc!r}); its other PRs land alone")
    finally:
        # Whatever this landing published stands for nothing once it gives the turn up.
        if ln.holds_turn():
            next_grant.publish(ln, turn.line_of(ln), None)
