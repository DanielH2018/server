"""What `queue_machine.schedule` answers for each state of the queue, as tables.

One table for each thing a landing asks for: the turn, the drafts to stack, whether its PR
may merge, and the rule that withholds the `next` grant (`test_land_next_grant.py` has who
is granted). `test_land_queue_machine.py` drives the same function through generated
landings.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_queue_schedule.py
"""

from dataclasses import replace

import pytest

from deploy_tools.land_lib import line
from deploy_tools.land_lib.core import invariants, queue_machine
from deploy_tools.land_lib.core.queue_machine import MAX_STACKED
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    Barred,
    Clears,
    Fact,
    Grant,
    Kind,
    Merge,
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


def _stacked(queue: QueueState) -> list[str]:
    return [g.place.pr for g in queue_machine.schedule(queue) if isinstance(g, Stack)]


def test_a_holder_stacks_the_oldest_ticket_first_and_a_place_with_none_before_it(
    tmp_path,
):
    places = line.here(tmp_path / "line")
    for pr, ticket in (("10465", "3"), ("9998", "1"), ("10458", "2")):
        places("join", pr, f"head-{pr}", ticket)
    # A place a landing on older code wrote, with no ticket.
    (tmp_path / "line" / "10470").write_text("head-10470\n")
    listed = tuple(
        Place(pr, head, int(ticket), Kind.K8S)
        for pr, head, ticket in (
            row.split() for row in places("waiting", str(line.FRESH_S)).splitlines()
        )
    )
    queue = QueueState(Place("1", "head-1", kind=Kind.K8S), Asks.MEMBERS, listed)
    assert _stacked(queue) == ["10470", "9998", "10458", "10465"]


@pytest.mark.parametrize(
    ("mine", "other", "takes"),
    [
        pytest.param(5, None, True, id="no-other-place-is_clean"),
        pytest.param(5, ("8", 6), True, id="a-younger-ticket-is_clean"),
        pytest.param(5, ("8", 5), True, id="an-equal-ticket-of-a-later-pr-is_clean"),
        pytest.param(0, ("6", 1), True, id="no-ticket-of-its-own-is_clean"),
        pytest.param(
            5, ("6", 5), False, id="an-equal-ticket-of-an-earlier-pr-is_flagged"
        ),
        pytest.param(5, ("8", 4), False, id="an-older-ticket-is_flagged"),
        pytest.param(5, ("8", 0), False, id="a-place-with-no-ticket-is_flagged"),
    ],
)
def test_schedule_grants_the_turn_to_the_oldest_ticket(mine, other, takes):
    others = () if other is None else (Place(other[0], ticket=other[1]),)
    queue = QueueState(Place("7", ticket=mine), Asks.TURN, others)
    assert queue_machine.schedule(queue) == ([Turn()] if takes else [])


NEXT_ME = Place("20", "head-20", 20, Kind.K8S)
OLDER, OLDER_GREEN = Place("15", "head-15", 15), Place("15", ticket=15)
SERIAL, UNREAD = (replace(NEXT_ME, kind=k) for k in (Kind.SERIAL, Kind.UNREAD))
ALONE = Withheld(NextRule.LANDS_ALONE)
ROOM = queue_machine.JOB_CAP - queue_machine.RUN_PEAK_JOBS


def _next(
    me: Place = NEXT_ME,
    places: tuple[Place, ...] = (),
    ahead: tuple[str, ...] = ("10", "11"),
    jobs: int = 0,
) -> list[Grant]:
    tip = "c1" if ahead else ""
    queue = QueueState(me, Asks.NEXT, places, ahead=ahead, tip=tip, jobs=jobs)
    return queue_machine.schedule(queue)


NOT_GRANTED = {
    "no-draft-to-stack": (_next(replace(NEXT_ME, head="")), None),
    "the-holder-published-no-tip": (_next(ahead=()), Withheld(NextRule.NO_TIP)),
    "in-the-holders-batch": (_next(ahead=("10", "20")), Withheld(NextRule.IN_BATCH)),
    "an-older-draft-waits": (
        _next(places=(OLDER,)),
        Withheld(NextRule.OLDER_TICKET, OLDER),
    ),
    "an-older-green-head-waits": (
        _next(places=(OLDER_GREEN,)),
        Withheld(NextRule.OLDER_TICKET, OLDER_GREEN),
    ),
    "a-serial-pr": (_next(SERIAL), ALONE),
    "its-files-unread": (_next(UNREAD), ALONE),
    "one-job-past-the-cap": (_next(jobs=ROOM + 1), Withheld(NextRule.JOB_CAP)),
}


@pytest.mark.parametrize(
    ("grants", "withheld"), NOT_GRANTED.values(), ids=NOT_GRANTED.keys()
)
def test_schedule_names_the_rule_that_withholds_next(grants, withheld):
    assert grants == ([withheld] if withheld else [])


def _drafts(*kinds: Kind | None) -> tuple[Place, ...]:
    return tuple(Place(str(n), f"head-{n}", n, kind) for n, kind in enumerate(kinds, 1))


def test_schedule_asks_for_no_kind_past_the_batchs_cap():
    holder = Place("99", "head-99", kind=Kind.K8S)
    known = _drafts(*[Kind.K8S] * (MAX_STACKED - 2), Kind.SERIAL)
    unread = Place("50", "head-50", 50)
    last = Place("51", "head-51", 51)
    queue = QueueState(holder, Asks.MEMBERS, (*known, unread, last))
    assert queue_machine.schedule(queue)[-1] == ReadKind(unread)
    full = replace(queue, places=(*known, replace(unread, kind=Kind.K8S), last))
    assert _stacked(full) == ["1", "2", "3", "4", "50"]
    assert not any(isinstance(g, ReadKind) for g in queue_machine.schedule(full))


@pytest.mark.parametrize(
    ("holder", "places", "unfit", "stacked"),
    [
        pytest.param(
            Kind.K8S, _drafts(Kind.QUIET, Kind.OTHER), (), ["1", "2"], id="is_clean"
        ),
        pytest.param(
            Kind.K8S,
            _drafts(Kind.SERIAL, Kind.K8S),
            (),
            ["2"],
            id="a-serial-draft-is_flagged",
        ),
        pytest.param(
            Kind.K8S,
            _drafts(Kind.UNREAD, Kind.K8S),
            (),
            ["2"],
            id="an-unread-draft-is_flagged",
        ),
        pytest.param(
            Kind.K8S,
            _drafts(Kind.K8S, Kind.K8S),
            ("1",),
            ["2"],
            id="an-unfit-draft-is_flagged",
        ),
        pytest.param(
            Kind.K8S,
            (Place("1"), *_drafts(None, Kind.K8S)[1:]),
            (),
            ["2"],
            id="a-place-with-no-head-is_flagged",
        ),
        pytest.param(
            Kind.SERIAL, _drafts(Kind.K8S), (), [], id="a-serial-holder-is_flagged"
        ),
        pytest.param(
            Kind.UNREAD, _drafts(Kind.K8S), (), [], id="an-unread-holder-is_flagged"
        ),
    ],
)
def test_schedule_stacks_only_the_drafts_that_need_not_land_alone(
    holder, places, unfit, stacked
):
    queue = QueueState(
        Place("99", "head-99", kind=holder),
        Asks.MEMBERS,
        places,
        unfit=frozenset(unfit),
    )
    assert _stacked(queue) == stacked


_UNREAD = QueueState(Place("7"), Asks.MERGE)
# Every fact read, each at the value a failed read gives it: the value that bars nothing.
_FAILED = replace(
    _UNREAD,
    hold="",
    in_window=False,
    first_budget_left=600,
    places=(),
    serial_lock=SerialLock.FREE,
    past_merge=False,
)
_LINE = _drafts(Kind.K8S)


def _asks_to_merge(kind: Kind, queue: QueueState) -> Grant:
    (grant,) = queue_machine.schedule(replace(queue, me=Place("7", kind=kind)))
    return grant


@pytest.mark.parametrize("kind", list(Kind))
def test_a_pr_of_any_kind_merges_when_every_read_failed(kind):
    assert _asks_to_merge(kind, _FAILED) == Merge()


@pytest.mark.parametrize(
    ("kind", "facts", "barred"),
    [
        pytest.param(
            Kind.K8S,
            replace(_FAILED, hold="held"),
            Barred(Rule.HOLD, Clears.NEVER),
            id="k8s-under-a-hold",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, places=_LINE),
            Barred(Rule.YIELDS, Clears.LINE_EMPTIES),
            id="serial-yields",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, serial_lock=SerialLock.ANOTHERS),
            Barred(Rule.SERIAL_LIVE, Clears.SERIAL_ENDS),
            id="serial-beside-serial",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, past_merge=True),
            Barred(Rule.PAST_MERGE, Clears.VERDICTS),
            id="serial-drains",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, past_merge=True, in_window=True),
            Barred(Rule.PAST_MERGE, Clears.NEVER),
            id="serial-in-the-window",
        ),
        pytest.param(
            Kind.K8S,
            replace(_FAILED, serial_lock=SerialLock.ANOTHERS),
            Barred(Rule.SERIAL_LIVE, Clears.SERIAL_ENDS),
            id="k8s-beside-serial",
        ),
        pytest.param(
            Kind.K8S,
            replace(_FAILED, serial_lock=SerialLock.ANOTHERS, in_window=True),
            Barred(Rule.SERIAL_LIVE, Clears.NEVER),
            id="k8s-beside-serial-in-the-window",
        ),
        pytest.param(
            Kind.UNREAD,
            replace(_FAILED, serial_lock=SerialLock.ANOTHERS),
            Barred(Rule.SERIAL_LIVE, Clears.SERIAL_ENDS),
            id="unread-beside-serial",
        ),
        pytest.param(
            Kind.K8S,
            replace(_FAILED, past_merge=True, in_window=True),
            Barred(Rule.WINDOW, Clears.NEVER),
            id="k8s-in-the-window",
        ),
        pytest.param(
            Kind.K8S,
            replace(_FAILED, in_window=True, stacked=True),
            Barred(Rule.WINDOW_STACKED, Clears.NEVER),
            id="a-stacked-k8s-draft-in-the-window",
        ),
    ],
)
def test_schedule_bars_a_merge_is_flagged(kind, facts, barred):
    assert _asks_to_merge(kind, facts) == barred


@pytest.mark.parametrize(
    ("kind", "facts"),
    [
        pytest.param(
            Kind.OTHER,
            replace(_FAILED, hold="held"),
            id="a-hold-beside-a-pr-of-no-role",
        ),
        pytest.param(
            Kind.QUIET,
            replace(_FAILED, hold="held", serial_lock=SerialLock.ANOTHERS),
            id="quiet-beside-serial",
        ),
        pytest.param(
            Kind.OTHER,
            replace(_FAILED, past_merge=True, in_window=True),
            id="the-window-beside-a-pr-of-no-role",
        ),
        pytest.param(
            Kind.K8S,
            replace(_FAILED, past_merge=True),
            id="k8s-beside-a-landing-past-its-merge",
        ),
        pytest.param(
            Kind.K8S, replace(_FAILED, in_window=True), id="k8s-alone-in-the-window"
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, places=_LINE, serial_lock=SerialLock.MINE),
            id="serial-holding-the-lock-never-yields",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, places=_LINE, first_budget_left=0),
            id="serial-past-its-first-budget",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, places=_LINE, in_window=True),
            id="serial-in-the-window-never-yields",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_FAILED, places=(Place("1"),)),
            id="serial-beside-a-place-with-no-head",
        ),
    ],
)
def test_schedule_bars_a_merge_is_clean(kind, facts):
    assert _asks_to_merge(kind, facts) == Merge()


def _failed(queue: QueueState, fact: Fact) -> QueueState:
    """`queue` with `fact` at the value a failed read gives it."""
    match fact:
        case Fact.HOLD:
            return replace(queue, hold=_FAILED.hold)
        case Fact.WINDOW:
            return replace(queue, in_window=_FAILED.in_window)
        case Fact.BUDGET:
            return replace(queue, first_budget_left=_FAILED.first_budget_left)
        case Fact.LINE:
            return replace(queue, places=_FAILED.places)
        case Fact.SERIAL_LOCK:
            return replace(queue, serial_lock=_FAILED.serial_lock)
        case Fact.PAST_MERGE:
            return replace(queue, past_merge=_FAILED.past_merge)
        case Fact.AHEAD | Fact.JOBS | Fact.MASTER:
            raise ValueError(f"no rule for a merge reads {fact}")


def _asked_in_order(kind: Kind, queue: QueueState) -> list[Grant]:
    """Each grant `schedule` returns before its `Merge`, every read answered as failed."""
    asked: list[Grant] = []
    while (grant := _asks_to_merge(kind, queue)) != Merge():
        asked.append(grant)
        if isinstance(grant, Read):
            queue = _failed(queue, grant.fact)
        else:
            queue = replace(queue, serial_lock=SerialLock.MINE)
    return asked


@pytest.mark.parametrize(
    ("kind", "given", "asked"),
    [
        pytest.param(Kind.QUIET, _UNREAD, [], id="quiet"),
        pytest.param(Kind.OTHER, _UNREAD, [Read(Fact.SERIAL_LOCK)], id="other"),
        pytest.param(
            Kind.K8S,
            _UNREAD,
            [Read(Fact.HOLD), Read(Fact.WINDOW), Read(Fact.SERIAL_LOCK)],
            id="k8s",
        ),
        pytest.param(
            Kind.K8S,
            replace(_UNREAD, stacked=True),
            [Read(Fact.WINDOW), Read(Fact.HOLD), Read(Fact.SERIAL_LOCK)],
            id="a-stacked-k8s-draft",
        ),
        pytest.param(
            Kind.SERIAL,
            _UNREAD,
            [
                Read(Fact.HOLD),
                Read(Fact.WINDOW),
                Read(Fact.BUDGET),
                Read(Fact.LINE),
                TakeSerialLock(),
                Read(Fact.PAST_MERGE),
            ],
            id="serial",
        ),
        pytest.param(
            Kind.SERIAL,
            replace(_UNREAD, serial_lock=SerialLock.MINE),
            [Read(Fact.HOLD), Read(Fact.WINDOW), Read(Fact.PAST_MERGE)],
            id="serial-holding-the-lock",
        ),
    ],
)
def test_schedule_asks_only_for_the_reads_a_kinds_rules_need(kind, given, asked):
    assert _asked_in_order(kind, given) == asked


@pytest.mark.parametrize(
    ("kind", "live", "past_merge", "holds"),
    [
        pytest.param(Kind.SERIAL, False, 0, True, id="serial-alone-is_clean"),
        pytest.param(
            Kind.SERIAL,
            False,
            1,
            False,
            id="serial-beside-a-landing-past-its-merge-is_flagged",
        ),
        pytest.param(Kind.SERIAL, True, 0, False, id="serial-beside-serial-is_flagged"),
        pytest.param(
            Kind.K8S, False, 3, True, id="k8s-beside-landings-past-their-merge-is_clean"
        ),
        pytest.param(Kind.K8S, True, 0, False, id="k8s-beside-serial-is_flagged"),
        pytest.param(Kind.QUIET, True, 0, True, id="quiet-beside-serial-is_clean"),
    ],
)
def test_serial_merges_alone(kind, live, past_merge, holds):
    assert invariants.serial_merges_alone(kind, live, past_merge) is holds


@pytest.mark.parametrize(
    ("stacked", "holds"),
    [
        pytest.param(["1", "2"], True, id="no-serial-pr-is_clean"),
        pytest.param(["9"], True, id="a-serial-pr-alone-is_clean"),
        pytest.param(["1", "9"], False, id="a-serial-member-is_flagged"),
        pytest.param(["9", "1"], False, id="a-serial-holder-with-members-is_flagged"),
    ],
)
def test_serial_lands_alone(stacked, holds):
    assert invariants.serial_lands_alone(stacked, {"9"}) is holds


@pytest.mark.parametrize(
    ("now", "holds"),
    [
        pytest.param(130, True, id="taken-within-the-bound-is_clean"),
        pytest.param(131, False, id="free-past-the-bound-is_flagged"),
    ],
)
def test_free_turn_is_taken(now, holds):
    # Freed at 100, by a landing ready since 50: the bound runs from the release.
    assert invariants.free_turn_is_taken(100, now, [50], 30) is holds
