"""Who takes the landing turn, which drafts its holder stacks, and when a PR may merge.

`schedule` is one pure function over what a landing has read of the queue
(`queue_state.QueueState`). `turn._wait` asks it before each try of the lock,
`batch_members.choose` asks it for the drafts to stack, `slots._ask` asks it whether a PR may
merge, and `batch_ahead.start_ahead` asks it for the `next` grant. It asks for each fact it needs with a `Read` or a `ReadKind`, in the order the rules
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

- a landing that holds the `next` grant is barred, whatever its PR changes;
- a k8s or serial PR is barred while `DEPLOY_HOLD` holds;
- every PR but a quiet one is barred while another landing holds the serial lock. A quiet PR
  waits on no promotion, so the serial landing's cannot fail it;
- outside the no-promotion window, a serial PR yields the turn while drafts stand in the
  line, before it takes the serial lock and while the first of its two merge budgets lasts;
- a serial PR takes the serial lock, and is barred while another landing is past its merge;
- inside the no-promotion window a k8s or serial PR is barred while another landing is past
  its merge, so one at a time waits out the window, and no holder stacks one.

Inside the window no landing reaches its verdict, so no bar clears there.

The `next` grant lets one waiting draft start its batch's CI run before the turn frees,
stacked on the tip the turn's holder tests. It goes to the oldest ticket outside the
holder's batch, passing over a draft whose head does not merge onto that tip, and only while
the run fits under GitHub's cap on concurrent jobs. The
landing that holds it merges nothing. While it waits, it drops that run once the holder
publishes another commit (`Drop`), because master never holds the tree of a red batch.
Once it holds the turn, it keeps that run only while master's tip holds the tree the run
was stacked on (`Keep`), and stacks again otherwise.
"""

from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Drop,
    Fact,
    Grant,
    Keep,
    Kind,
    Merge,
    Next,
    NextRule,
    Place,
    QueueState,
    Read,
    ReadKind,
    Rule,
    SerialLock,
    Stack,
    TakeSerialLock,
    Turn,
    Withheld,
)

# DECIDED: 6. The operator set it on 2026-11-15 (D10 in docs/deploy/ci/ci-throughput.md): on 2026-11-14,
# 6 to 7 live landings spent about 1,700 of the 5,000 core calls an hour and 2,250 of the 5,000
# GraphQL calls. Lower it from data.
SLOTS = 6
# DECIDED: 2400 s, the longest a serial PR in the turn waits for the landings past their merge
# (`Clears.VERDICTS`). On 2026-11-18 and 2026-11-19 every landing that settled took 7 to
# 2209 s from its merge to its verdict (the `landing-annotation` records' wait_ci plus
# deploy). A landing stuck on a soak for longer would otherwise hold the turn for two merge
# budgets.
DRAIN_S = 2400
# How many PRs one batch holds, the holder's own included; the batch's gate reads no more.
# DECIDED: 6. The operator raised it from 4 on 2026-11-27 (docs/archive/landing-speed.md): every batch
# in that day's burst was full while 10 or more PRs stood in line. A larger batch is red more
# often, and a red batch splits; lower it from the red-batch rate.
MAX_STACKED = 6
# DECIDED: 20, the concurrent jobs GitHub's free plan runs. The operator ruled out a paid plan
# and self-hosted runners on 2026-11-20, so a run under the `next` grant starts only while it
# fits under the cap beside the jobs in flight.
JOB_CAP = 20
# The most jobs one CI run keeps queued or running at once. The full runs measured peaked at
# 9 to 15 (docs/archive/landing-speed.md, *A run's jobs in flight*).
RUN_PEAK_JOBS = 15
# The seconds after its start in which a CI run may still create jobs. The legs that wait on
# a build started 100 to 130 s into the runs measured.
RUN_FANOUT_S = 150

# The starts in a row under the `next` grant that may fail on one holder commit and draft
# head: a second try outlasts a transient GitHub error, and a lasting failure stops there.
START_TRIES = 2

# DECIDED: one hour, the most a bulk landing yields to single-task landings that asked after
# it, which bounds its wait however many of them arrive. A turn merges a PR every 220 to
# 250 s (docs/deploy/landing/landing-architecture.md, *What a turn costs*), so a single-task
# landing passes up to about 15 PRs of a fan-out's line. Raise it if single-task sessions
# still wait on bulk ones; lower it if bulk landings are kept waiting.
BULK_BEHIND_NS = 3600 * 10**9

# The kinds of PR that change a k8s role, which a hold and the no-promotion window bar.
_RENDERS = (Kind.K8S, Kind.SERIAL)
# The kinds no batch holds. A serial PR lands alone (`invariants.serial_lands_alone`).
_ALONE = (Kind.SERIAL, Kind.UNREAD)


def run_jobs(age_s: float, unfinished: int) -> int:
    """The jobs to count for one CI run in flight, `age_s` after it started.

    GitHub lists a job only once the run has created it. A run younger than `RUN_FANOUT_S`
    therefore counts as its peak, however few jobs it lists, and an older one as the jobs
    it has not finished.
    """
    if age_s < RUN_FANOUT_S:
        return max(unfinished, RUN_PEAK_JOBS)
    return unfinished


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
    the cap, so the holder reads no PR's files it will not stack. A draft in the batch
    ahead is that batch's holder's to merge, so no other landing stacks it. A single-task
    holder stacks no bulk draft, so its batch stays as small as its own lane makes it.

    A holder that started its batch's run under the `next` grant gets a `Keep` instead,
    while master's tip holds the tree that run was stacked on.
    """
    if queue.stacked_on:
        if queue.master is None:
            return [Read(Fact.MASTER)]
        if queue.master == queue.stacked_on:
            return [Keep()]
    if queue.me.kind in _ALONE:
        return []
    left_out = queue.unfit | set(queue.ahead or ())
    grants: list[Grant] = []
    for place in sorted((p for p in queue.places or () if p.head), key=order):
        if len(grants) >= max_stacked - 1:
            break
        if place.pr in left_out or place.kind in _ALONE:
            continue
        if place.bulk and not queue.me.bulk:
            continue
        if place.kind is None:
            return [*grants, ReadKind(place)]
        grants.append(Stack(place))
    return grants


def _next(queue: QueueState) -> list[Grant]:
    """The `next` grant, for the oldest draft outside the batch the turn's holder tests.

    The draft's run would test a tree that holds the holder's batch, so the grant needs a
    tip the holder published. A place that ranks first takes the turn first, and its
    merge would move master off that tip, so only the first-ranked place outside the holder's
    batch is granted. A place whose head does not merge onto that tip is passed over: its
    turn most likely ends `merge-conflict` and merges nothing, so a younger draft's run on
    the tip can still be kept. It keeps its ticket, and with it the turn's order. Every
    other older place, a serial or unread one or one whose start failed, withholds the
    grant. A serial PR lands alone, with a run on the master of its own turn.
    The cheapest read comes first: the tip, then the PR's files, then the jobs in flight.

    A landing that holds the grant with a run gets a `Drop` once the holder publishes that
    its batch is red, or a commit other than the one the run was stacked on. It gets
    nothing while the holder publishes that commit or none. A holder publishes none when it
    gives the turn up after its merges, when master may hold the tree the run tests.

    A waiting draft that is not granted gets the `Withheld` of the rule that refuses it. A
    draft whose run failed to start `START_TRIES` times in a row on the holder's commit is
    withheld until the holder publishes another commit or the head changes, so a failure
    that lasts does not repeat its GitHub writes on every poll. A draft whose head did not
    merge onto the holder's commit is withheld on its first failure, until either changes.
    """
    me = queue.me
    if not me.head:
        return []
    if queue.ahead is None:
        return [Read(Fact.AHEAD)]
    if queue.run_on:
        moved = queue.ahead_red or queue.tip not in ("", queue.run_on)
        return [Drop()] if moved else []
    if not queue.ahead:
        return [Withheld(NextRule.NO_TIP)]
    if me.pr in queue.ahead:
        return [Withheld(NextRule.IN_BATCH)]
    # DECIDED: 2026-12-04, the operator ruled that a younger draft takes the grant past an
    # older one whose head conflicts with the holder's batch, and in no other case.
    others = (
        p
        for p in queue.places or ()
        if p.pr not in queue.ahead
        and not (p.conflicts_on and p.conflicts_on == queue.tip)
    )
    older = min((p for p in others if order(p) < order(me)), key=order, default=None)
    if older:
        return [Withheld(NextRule.OLDER_TICKET, older)]
    failed = queue.failed_start
    if failed and (failed.tip, failed.head) == (queue.tip, me.head):
        if failed.conflict_tree:
            return [Withheld(NextRule.CONFLICTS)]
        if failed.tries >= START_TRIES:
            return [Withheld(NextRule.START_FAILED)]
    if me.kind is None:
        return [ReadKind(me)]
    if me.kind in _ALONE:
        return [Withheld(NextRule.LANDS_ALONE)]
    if queue.jobs is None:
        return [Read(Fact.JOBS)]
    if queue.jobs + RUN_PEAK_JOBS > JOB_CAP:
        return [Withheld(NextRule.JOB_CAP)]
    return [Next()]


def _unless(in_window: bool, clears: Clears) -> Clears:
    return Clears.NEVER if in_window else clears


# DECIDED: 2026-11-27, the operator ruled that a serial PR yields the turn while landings
# stand in the line, for at most the first of its two merge budgets.
def _yields(queue: QueueState) -> Grant | None:
    """The read or the bar of a serial PR's yield to the line; None when it does not yield.

    It yields only before it takes the serial lock, so the landings it yields to never wait
    for it, and only while the first of its two merge budgets lasts. It then takes the turn
    whoever stands in the line.
    """
    if queue.serial_lock is SerialLock.MINE:
        return None
    if queue.first_budget_left is None:
        return Read(Fact.BUDGET)
    if queue.first_budget_left <= 0:
        return None
    if queue.places is None:
        return Read(Fact.LINE)
    if any(place.head for place in queue.places):
        return Barred(Rule.YIELDS, Clears.LINE_EMPTIES)
    return None


def _merge(queue: QueueState) -> Grant:
    if queue.holds_next:
        return Barred(Rule.NEXT, Clears.NEVER)
    kind = queue.me.kind
    renders = kind in _RENDERS
    if renders and queue.stacked:
        if queue.in_window is None:
            return Read(Fact.WINDOW)
        if queue.in_window:
            return Barred(Rule.WINDOW_STACKED, Clears.NEVER)
    if renders:
        if queue.hold is None:
            return Read(Fact.HOLD)
        if queue.hold:
            return Barred(Rule.HOLD, Clears.NEVER)
        if queue.in_window is None:
            return Read(Fact.WINDOW)
    in_window = renders and bool(queue.in_window)
    if kind is Kind.SERIAL:
        yields = None if in_window else _yields(queue)
        if yields:
            return yields
        if queue.serial_lock is None:
            return TakeSerialLock()
        if queue.serial_lock is SerialLock.ANOTHERS:
            return Barred(Rule.SERIAL_LIVE, _unless(in_window, Clears.SERIAL_ENDS))
        if queue.past_merge is None:
            return Read(Fact.PAST_MERGE)
        if queue.past_merge:
            return Barred(Rule.PAST_MERGE, _unless(in_window, Clears.VERDICTS))
    elif kind is not Kind.QUIET:
        if queue.serial_lock is None:
            return Read(Fact.SERIAL_LOCK)
        if queue.serial_lock is SerialLock.ANOTHERS:
            return Barred(Rule.SERIAL_LIVE, _unless(in_window, Clears.SERIAL_ENDS))
    if in_window:
        if queue.past_merge is None:
            return Read(Fact.PAST_MERGE)
        if queue.past_merge:
            return Barred(Rule.WINDOW, Clears.NEVER)
    return Merge()


def schedule(queue: QueueState, max_stacked: int = MAX_STACKED) -> list[Grant]:
    """What the landing at `queue.me` may do now, by what it asks for.

    Args:
        queue: The queue as the landing has read it.
        max_stacked: How many PRs a batch holds, the holder's own included. The replay
            simulator (`sim/simulator.py`) sets it to compare batch sizes.

    Returns:
        For `Asks.TURN`, a `Turn` or nothing. For `Asks.MEMBERS`, a `Stack` for each draft
        to stack, in order, then a `ReadKind` when the next draft's kind is not read; or a
        `Keep`, or the `Read` of master's tree, for a holder whose run started under the
        `next` grant. For `Asks.NEXT`, a `Next`; a `Drop` for a landing whose run under the
        grant stands for nothing; the read the next rule needs; the `Withheld` of the rule
        that refuses a waiting draft; or nothing for a landing with no draft, or with a run
        that stands. For
        `Asks.MERGE`, one grant: a `Merge`, the `Barred` of the first rule that bars it, the
        `Read` the next rule needs, or a `TakeSerialLock`.
    """
    if queue.asks is Asks.TURN:
        return _turn(queue)
    if queue.asks is Asks.MEMBERS:
        return _members(queue, max_stacked)
    if queue.asks is Asks.NEXT:
        return _next(queue)
    return [_merge(queue)]
