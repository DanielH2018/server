"""Who takes the landing turn, which drafts its holder stacks, and when a PR may merge.

`schedule` is one pure function over what a landing has read of the queue
(`queue_state.QueueState`). `turn._wait` asks it before each try of the lock,
`batch_members.choose` asks it for the drafts to stack, and `slots._ask` asks it whether a PR
may merge. It asks for each fact it needs with a `Read` or a `ReadKind`, in the order the rules
need them, so a landing reads nothing a rule did not ask for. The landing fails each read
open (`live_limit.fail_open`): a read that fails bars nothing.

The landings are served first come, first served, by the ticket each holds (`line.py`): a
landing tries the lock only when no fresh place ranks before it (`order`), and a holder stacks
the drafts that rank first. The `flock` stays the only mutual exclusion. Two landings that
both read themselves as first both try it, and it admits one.

A landing that a fan-out or a milestone lands stands in the bulk lane (`lane.py`), so a
single-task landing goes ahead of it and its session can be closed out. A bulk place ranks as
if it had asked `BULK_BEHIND_NS` later than it did, so a single-task landing passes only the
bulk landings that asked less than that before it. A holder in the single-task lane stacks no
bulk draft, and a bulk holder stacks either lane's.

The rules for a merge, by the kind of the PR (`queue_state.Kind`):

- a k8s PR is barred while `DEPLOY_HOLD` holds;
- inside the no-promotion window a k8s PR is barred while another landing is past its merge,
  so one at a time waits out the window, and no holder stacks one.

No landing waits out a bar: each ends the landing `refused`. A PR whose commit must deploy
alone meets no rule here, because `promote` isolates that commit (`promote_lib/serial.py`).
A PR that changes a forward-only pin's role still joins no batch (`queue_state.NO_BATCH`).
"""

from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Fact,
    FLUX_APPLIES,
    Grant,
    Merge,
    NO_BATCH,
    Place,
    QueueState,
    Read,
    ReadKind,
    Rule,
    Stack,
    Turn,
)

# DECIDED: 6. The operator set it on 2026-11-15 (docs/deploy/ci/ci-throughput.md, *The limit on
# live landings*): 6 to 7 live landings spent about 1,700 of the 5,000 core calls an hour and
# 2,250 of the 5,000 GraphQL calls. Lower it from data.
SLOTS = 6
# How many PRs one batch holds, the holder's own included; the batch's gate reads no more.
# DECIDED: 6. The operator raised it from 4 on 2026-11-27, because every batch was full while more
# PRs stood in line. A larger batch is red more often, and a red batch splits; lower it from the
# red-batch rate.
MAX_STACKED = 6
# DECIDED: one hour, the most a bulk landing yields to single-task landings that asked after
# it, which bounds its wait however many of them arrive. Raise it if single-task sessions still
# wait on bulk ones; lower it if bulk landings are kept waiting.
BULK_BEHIND_NS = 3600 * 10**9


def order(place: Place) -> tuple[int, str]:
    """Where `place` ranks in the line: the lower, the sooner it takes the turn.

    A bulk place ranks `BULK_BEHIND_NS` behind its ticket. Equal ranks go in PR order. A
    place with no ticket ranks before every ticket, so a landing on older code, which holds
    none, is never kept waiting by one that does.
    """
    return place.ticket + (BULK_BEHIND_NS if place.bulk else 0), place.pr


def _turn(queue: QueueState) -> list[Grant]:
    """The turn, when no other place ranks before the landing's own (`order`)."""
    first = all(order(queue.me) <= order(place) for place in queue.places or ())
    return [Turn()] if first else []


def _members(queue: QueueState, max_stacked: int) -> list[Grant]:
    """The drafts the holder stacks, in `order`, up to `max_stacked` PRs a batch.

    It asks for the kind of one place at a time, in stacking order, and of no place past
    the cap, so the holder reads no PR's files it will not stack. A single-task
    holder stacks no bulk draft, so its batch stays as small as its own lane makes it.
    """
    if queue.me.kind in NO_BATCH:
        return []
    grants: list[Grant] = []
    for place in sorted((p for p in queue.places or () if p.head), key=order):
        if len(grants) >= max_stacked - 1:
            break
        if place.pr in queue.unfit or place.kind in NO_BATCH:
            continue
        if place.bulk and not queue.me.bulk:
            continue
        if place.kind is None:
            return [*grants, ReadKind(place)]
        grants.append(Stack(place))
    return grants


def _merge(queue: QueueState) -> Grant:
    if queue.me.kind not in FLUX_APPLIES:
        return Merge()
    if queue.stacked:
        if queue.in_window is None:
            return Read(Fact.WINDOW)
        if queue.in_window:
            return Barred(Rule.WINDOW_STACKED)
    if queue.hold is None:
        return Read(Fact.HOLD)
    if queue.hold:
        return Barred(Rule.HOLD)
    if queue.in_window is None:
        return Read(Fact.WINDOW)
    if queue.in_window:
        if queue.past_merge is None:
            return Read(Fact.PAST_MERGE)
        if queue.past_merge:
            return Barred(Rule.WINDOW)
    return Merge()


def schedule(queue: QueueState, max_stacked: int = MAX_STACKED) -> list[Grant]:
    """What the landing at `queue.me` may do now, by what it asks for.

    Args:
        queue: The queue as the landing has read it.
        max_stacked: How many PRs a batch holds, the holder's own included.

    Returns:
        For `Asks.TURN`, a `Turn` or nothing. For `Asks.MEMBERS`, a `Stack` for each draft
        to stack, in order, then a `ReadKind` when the next draft's kind is not read. For
        `Asks.MERGE`, one grant: a `Merge`, the `Barred` of the first rule that bars it, or
        the `Read` the next rule needs.
    """
    if queue.asks is Asks.TURN:
        return _turn(queue)
    if queue.asks is Asks.MEMBERS:
        return _members(queue, max_stacked)
    return [_merge(queue)]
