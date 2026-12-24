"""A waiting draft whose head conflicts with the holder's batch, and the drafts behind it.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_next_conflict.py

The operator's ruling of 2026-12-04: a younger draft takes the `next` grant past the front
draft only when the front draft's head conflicts with the holder's batch. The schedule
table holds the cases the ruling lists. `test_land_queue_schedule.py` has the other rules
that withhold `next`, and `test_land_batch_ahead.py` the rest of a run under the grant.
"""

from dataclasses import replace

import pytest

from _land_batch_fakes import (
    AHEAD,
    OWN,
    ask_next,
    head_of,
    land,
    merging_ahead,
    releases,
    ticket_of,
    waiting_behind,
)
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.landing import BRANCH
from deploy_tools.land_lib.outcome import Outcome, Verdict
from deploy_tools.land_lib.core.queue_state import (
    Asks,
    FailedStart,
    Kind,
    Next,
    NextRule,
    Place,
    QueueState,
    Withheld,
)

TIP = "c1"
ME = Place("20", "head-20", 20, Kind.K8S)
FRONT = Place("15", "head-15", 15, Kind.K8S)
CONFLICTS = replace(FRONT, conflicts_on=TIP)
UNREAD = replace(FRONT, kind=Kind.UNREAD)
EARLIER_TIP = replace(FRONT, conflicts_on="c0")


def _next(places=(), failed_start=None):
    queue = QueueState(
        ME,
        Asks.NEXT,
        places,
        ahead=("10", "11"),
        tip=TIP,
        jobs=0,
        failed_start=failed_start,
    )
    return queue_machine.schedule(queue)


@pytest.mark.parametrize(
    ("places", "granted"),
    [
        pytest.param((CONFLICTS,), Next(), id="the-front-draft-conflicts"),
        pytest.param(
            (UNREAD,),
            Withheld(NextRule.OLDER_TICKET, UNREAD),
            id="the-front-drafts-files-are-unread",
        ),
        # Its landing records no conflict for a start a GitHub error failed.
        pytest.param(
            (FRONT,),
            Withheld(NextRule.OLDER_TICKET, FRONT),
            id="the-front-drafts-start-failed-on-a-github-error",
        ),
        pytest.param(
            (CONFLICTS, replace(CONFLICTS, pr="16", ticket=16)),
            Next(),
            id="two-conflicting-drafts-at-the-front",
        ),
        pytest.param(
            (EARLIER_TIP,),
            Withheld(NextRule.OLDER_TICKET, EARLIER_TIP),
            id="a-conflict-on-an-earlier-tip",
        ),
    ],
)
def test_a_younger_draft_takes_next_past_the_front_draft_only_on_a_conflict(
    places, granted
):
    assert _next(places) == [granted]


def test_a_draft_whose_head_conflicts_with_the_tip_is_withheld_on_its_first_failure():
    failed = FailedStart(TIP, ME.head, 1, "tree-c1")
    assert _next(failed_start=failed) == [Withheld(NextRule.CONFLICTS)]


def _conflicts_on(the_line, pr: str) -> str:
    """The commit PR `pr`'s place reads as conflicting with, to another landing's stand."""
    reply = the_line("stand", "8", head_of("8"), ticket_of("8")).splitlines()[1:]
    return next((row.split() + [""])[2] for row in reply if row.split()[0] == pr)


def test_a_head_that_does_not_merge_onto_the_tip_is_withheld_at_once_and_recorded(
    batch_of,
):
    ln, _, the_line, tip = waiting_behind(batch_of, conflicts=(head_of(OWN),))
    the_line("join", OWN, head_of(OWN), "1")
    released = releases(ln)
    release, why = ask_next(ln)
    assert release is None and f"does not merge onto {tip[:8]}" in why
    assert _conflicts_on(the_line, OWN) == tip
    # GitHub refuses that merge every time, so the landing asks no second time.
    assert ask_next(ln) == (None, why) and len(released) == 1


@pytest.mark.parametrize(
    ("merged", "takes_its_turn"),
    [
        pytest.param(AHEAD, False, id="master-holds-the-tip_is_flagged"),
        pytest.param(AHEAD[:1], True, id="master-holds-part-of-the-tip_is_clean"),
    ],
)
def test_a_conflicting_draft_ends_merge_conflict_before_its_turn(
    batch_of, capsys, merged, takes_its_turn
):
    ln, hub, *_ = waiting_behind(batch_of, conflicts=(head_of(OWN),))
    ln.tools = merging_ahead(hub, ln, *merged)
    verdict = None
    try:
        land(ln)
    except Outcome as exc:
        verdict = exc.verdict
    assert (verdict == Verdict.MERGE_CONFLICT) is not takes_its_turn
    assert ("took the landing turn" in capsys.readouterr().out) is takes_its_turn


def test_a_conflict_that_reaches_master_between_the_check_and_the_take_ends_the_turn_first(
    batch_of, capsys
):
    ln, hub, *_ = waiting_behind(batch_of, conflicts=(head_of(OWN),))
    try_turn = ln.tools.try_turn

    def take_as_the_holder_merges():
        release = try_turn()
        if release:
            hub.merge_outside(*AHEAD)
        return release

    ln.tools = replace(ln.tools, try_turn=take_as_the_holder_merges)
    with pytest.raises(Outcome) as ended:
        land(ln)
    assert ended.value.verdict == Verdict.MERGE_CONFLICT
    assert f"whose tree {BRANCH} now holds" in ended.value.error
    assert "updating its branch" not in capsys.readouterr().out
