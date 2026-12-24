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

`batch_stack.py` stacks the branch, opens the batch's pull request and waits for its run.
`batch_ahead.py` starts and keeps the run a waiting draft starts under the `next` grant.
`batch_members.py` says what a member is and chooses the members. A member merges under its
PR's title, whatever `--subject` its own landing was given.

A run can start before the turn. The landing that holds the turn publishes the commit its
run tests beside the line (`next_grant.py`): its batch's tip, or its own PR's head once
master's tip is that head's ancestor (`stale_base.update_for_run`). One waiting draft at a
time holds the `next` grant (`batch_ahead.start_ahead`), stacks its own batch on that commit and opens
its pull request, so its run overlaps the holder's run and merges. It merges nothing under the grant. While it waits,
it reads the holder's record on each poll. A record that reads `next_grant.RED` or names
another commit means the batch ahead never reaches master. The holder writes `RED` when its
batch turns red, and replaces it with its own head when it publishes the commit its own run
tests. The landing then cancels its run, drops the branch and gives the grant up
(`batch_ahead._drop_ahead`). A record that names no commit keeps the run, because a holder writes none
when it gives the turn up after its merges. Once it holds
the turn, `queue_machine.schedule` keeps that run only while master's tip holds the tree the run
was stacked on, which is so once every PR of the batch ahead has merged and nothing else
has (`batch_ahead._kept`). The batch then merges on that master commit as any batch does. Otherwise the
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

from collections.abc import Callable
from functools import partial

from deploy_tools.land_lib import batch_github as hub
from deploy_tools.land_lib import (
    gh_read,
    line,
    merge,
    next_grant,
    slots,
    stale_base,
    turn,
)
from deploy_tools.land_lib.batch_ahead import (
    _discard_ahead,
    _kept,
    refuse_conflict,
    start_ahead,
)
from deploy_tools.land_lib.batch_members import (
    MEMBER_TIMEOUT_S,
    Member,
    TurnGivenBack,
    answer,
    choose,
)
from deploy_tools.land_lib.batch_stack import _TURN_LOST, _open, _test
from deploy_tools.land_lib.core.queue_state import Place
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import Outcome, Verdict, say
from lib.progress import OnChange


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
        why = f"PR #{ln.opts.pr}'s own run is red too, so {named} go back to the line"
    else:
        why = f"PR #{ln.opts.pr}'s own run was not red, so {named} each land alone"
    say(why, at=ln.tools.now())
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
        if not any(
            (p.pr, p.head) == (pr, member.head)
            for p in line.waiting(turn.line_of(ln), ln.opts.pr)
        ):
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
    CI run, which is the one case `merge.await_merge` asks for the turn with a head. The ask
    that forms the batch adds the seconds of its run to the seconds in line it returns. A
    later ask returns its own seconds in line alone: `merge.await_merge` reads any seconds as
    a wait it must poll again after, so repeating the run's would keep a green head from its
    merge.

    While that draft waits for the turn, the landing asks for the `next` grant
    (`start_ahead`), and says why it holds none each time that reason changes. A draft whose
    head did not merge onto the holder's commit under the grant ends `merge-conflict` before
    its turn once master holds that commit's tree (`refuse_conflict`). The same check runs
    again as the turn's first step, before the branch update, for a holder that freed the
    turn between a poll's read of master and its try of the lock. Once it holds the turn it keeps the run it started under the grant, or
    forms its batch then (`_kept`), and a run it does not keep loses its branch and its CI
    runs.
    """

    def take(draft: str) -> tuple[bool, int]:
        batches = bool(draft) and ln.opts.batch and not ln.lands_alone
        withheld = OnChange(_say_withheld)
        batched = 0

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
                # The holder may have freed the turn after this poll's check read master.
                refuse_conflict(ln, draft)
                # The tip the last holder published is not this landing's.
                next_grant.publish(ln, turn.line_of(ln), None)
                # Before the draft's run, so a PR its merge would be refused spends no run.
                slots.refuse_before_merge(ln, draft)
                # A rate-limit wait in those rules can end without the turn (`turn.held`).
                in_turn = ln.holds_turn()
            if in_turn and batches and not ln.lands_alone:
                try:
                    kept = _kept(ln, draft)
                    batched = form(ln, draft) if kept is None else kept
                    ln.batched_s = batched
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
        return in_turn, waited + batched

    ln.announce_run = partial(_announce, ln)
    ln.refuse_before_turn = partial(refuse_conflict, ln)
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
            say("giving the landing turn up", at=ln.tools.now())
