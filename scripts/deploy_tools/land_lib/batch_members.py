"""Which drafts a landing batch holds: the checks that admit one, and the answers it is sent.

A member is a draft from the line, written there by a landing of the holder's own user, that
the holder would have been allowed to land: `merge.arm_merge` runs on it with the holder's
options, the landing policy included. Its own landing ran the same checks with its own
options before it stood in the line. `queue_machine.schedule` names the drafts to stack,
oldest first, and leaves a serial PR (`live_limit.kind`) in the line. A fork's branch is left
there too. `batch.py` stacks, tests and merges the members this module chooses.

A member's gh read that GitHub refuses for its rate waits out the limit with the holder's
turn given back (`Landing.without_turn`), and ends the batch (`TurnGivenBack`).
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

from deploy_tools.land_lib import (
    classify,
    gh_read,
    line,
    live_limit,
    merge,
    slots,
    turn,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Kind,
    Place,
    QueueState,
    ReadKind,
    Stack,
)
from deploy_tools.land_lib.landing import BRANCH, Landing
from deploy_tools.land_lib.outcome import Outcome, say
from deploy_tools.land_lib.transitions import Transitions

# The seconds one member's merge may take.
MEMBER_TIMEOUT_S = 600


@dataclass
class Member:
    """A draft from the line that the batch tests after the holder's own PR.

    Attributes:
        ln: A landing of the member's PR, armed with the holder's options.
        head: The head its own landing stood in the line with.
    """

    ln: Landing
    head: str


CONFLICTS_WITH_MASTER = f"it conflicts with {BRANCH}"


class TurnGivenBack(Outcome):
    """A member's rate-limit wait gave the holder's landing turn back, which ends the batch."""


def _wait_without_turn[T](
    holder: Landing, member: Landing, wait: Callable[[], T], reason: str
) -> T:
    """`wait()` for the PR `member` lands, with the turn `holder` holds given back meanwhile.

    Raises:
        TurnGivenBack: always, once the wait returns.
    """
    holder.without_turn(wait, reason)
    pr = member.opts.pr
    why = f"PR #{pr}'s merge gave the landing turn back {reason}"
    raise TurnGivenBack(1, f"PR #{pr} — {why}", error=why)


def answer(ln: Landing, member: Member, what: str) -> None:
    """Write `what` into the member's place in the line, for its own landing to read."""
    pr = member.ln.opts.pr
    try:
        turn.line_of(ln)("answer", pr, member.head, what)
    except OSError as exc:
        say(f"could not write {what or 'no answer'} into PR #{pr}'s place ({exc})")


def kind_of(ln: Landing, head: str) -> tuple[Kind, str]:
    """What `ln`'s PR changes at `head`, and why that kind lands alone; "" when it stacks."""
    try:
        kind = live_limit.kind(ln.changed_paths(head))
    except (gh_read.GhReadFailed, ValueError) as exc:
        return Kind.UNREAD, f"its files could not be read ({exc})"
    serial = kind is Kind.SERIAL
    return kind, f"it changes {live_limit.SERIAL_WHAT}" if serial else ""


def _unfit(member: Landing, head: str) -> str:
    """Why the PR `member` lands cannot be stacked at `head`; "" when it can."""
    view = member.view("isDraft,state,mergeable,headRefOid")
    if view.get("state") != "OPEN" or view.get("isDraft") is not True:
        return "it is no longer an open draft"
    if view.get("headRefOid") != head:
        return "its head moved after its landing stood in the line"
    if view.get("mergeable") == "CONFLICTING":
        return CONFLICTS_WITH_MASTER
    where = member.view("baseRefName,isCrossRepository")
    if (
        where.get("isCrossRepository") is not False
        or where.get("baseRefName") != BRANCH
    ):
        return f"it is not a branch of this repository into {BRANCH}"
    return ""


def landing_of(ln: Landing, pr: str) -> Landing:
    """A landing of the draft `pr` with `ln`'s options, to check and merge it in `ln`'s batch."""
    opts = replace(ln.opts, pr=pr, subject="", merge_timeout=MEMBER_TIMEOUT_S)
    member = Landing(opts, ln.tools, ln.classifier)
    member.transitions = Transitions(pr, None)
    member.step_out_of_turn = partial(_wait_without_turn, ln, member)
    member.turn_lost = ln.turn_lost
    member.holds_turn = ln.holds_turn
    return member


def _why_not[T](check: Callable[[], T], failed: Callable[[str], T]) -> T:
    """What `check` returns, or `failed` of the error of the `Outcome` it raises.

    Raises:
        TurnGivenBack: from `check`, which ends the batch.
    """
    try:
        return check()
    except TurnGivenBack:
        raise
    except Outcome as exc:
        return failed(exc.error)


def _left_out(ln: Landing, member: Member, why: str) -> bool:
    """Whether `why` leaves `member` out of `ln`'s batch; it says so, and answers a conflict."""
    if not why:
        return False
    say(f"leaving PR #{member.ln.opts.pr} out of the batch: {why}")
    if why == CONFLICTS_WITH_MASTER:
        answer(ln, member, line.CONFLICT)
    return True


def _bars(member: Landing, head: str) -> str:
    """Why `member`'s draft may not be stacked at `head`; "" when it may.

    `schedule` has already granted its place in the batch.
    """
    why = _unfit(member, head) or slots.bar_member(member, head)
    if not why:
        merge.arm_merge(member)
    if not why and member.pinned_head not in ("", head):
        why = "the landing policy checked another head"
    return why


def choose(ln: Landing, head: str, ahead: tuple[str, ...] = ()) -> list[Member]:
    """The drafts in the line this landing may stack behind its own `head`, oldest first.

    `queue_machine.schedule` names them: it decides the order and the cap, and leaves out a
    PR that must land alone and a PR of the batch `ahead`. This reads each draft's files as
    `schedule` asks for them, and runs the checks outside the queue's rules (`_bars`) on
    each draft it grants.
    """
    try:
        waiting = turn.waiting(ln)
    except OSError as exc:
        say(f"could not read the line for the landing turn ({exc}); no batch")
        return []
    if not waiting:
        say(f"no batch: no other draft stands in the line behind PR #{ln.opts.pr}")
        return []
    # `_merge_members` merges a member only inside this landing's two merge budgets.
    if ln.opts.merge_timeout < MEMBER_TIMEOUT_S:
        say(
            f"no batch: merge_timeout={ln.opts.merge_timeout}s is under the "
            f"{MEMBER_TIMEOUT_S}s one member's merge may take"
        )
        return []
    kind, why = kind_of(ln, head)
    queue = QueueState(
        Place(ln.opts.pr, head, kind=kind), Asks.MEMBERS, tuple(waiting), ahead=ahead
    )
    # DECIDED: the landing's code is compared with master here, once, and not again before a
    # member's merge. Until the last member merges, master moves only by this batch's own
    # merges, so a member merges under the code and the policy that admitted it.
    if queue_machine.schedule(queue):
        why = classify.code_lags_master(ln)
        if why and ln.hand_over_turn:
            ln.hand_over_turn(
                f"this landing holds the landing turn, and {why}; a landing of PR "
                f"#{ln.opts.pr} from a checkout of origin/{BRANCH} takes the turn over to "
                "test the drafts in the line"
            )
    if why:
        say(f"no batch: PR #{ln.opts.pr} lands alone, because {why}")
        return []
    checked: dict[str, Member] = {}
    members: list[Member] = []
    while True:
        stacked = {member.ln.opts.pr for member in members}
        grant = next(
            (
                g
                for g in queue_machine.schedule(queue)
                if not (isinstance(g, Stack) and g.place.pr in stacked)
            ),
            None,
        )
        if isinstance(grant, ReadKind):
            place = grant.place
            member = checked[place.pr] = Member(landing_of(ln, place.pr), place.head)
            say(
                f"checking PR #{place.pr} from the line, as this landing checked its own PR"
            )
            kind, why = _why_not(
                partial(kind_of, member.ln, place.head), lambda why: (Kind.UNREAD, why)
            )
            _left_out(ln, member, why)
            places = tuple(
                replace(p, kind=kind) if p == place else p for p in queue.places or ()
            )
            queue = replace(queue, places=places)
        elif isinstance(grant, Stack):
            member = checked[grant.place.pr]
            why = _why_not(partial(_bars, member.ln, member.head), str)
            if _left_out(ln, member, why):
                queue = replace(queue, unfit=queue.unfit | {grant.place.pr})
                continue
            # The merge wait ends, and merges nothing, if the head moves from the one stacked.
            member.ln.pinned_head = member.ln.tested_head = member.head
            members.append(member)
        else:
            return members
