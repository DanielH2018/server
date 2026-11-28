"""The replay simulator, over journal lines written the way `transitions.py` writes them.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay.py
"""

from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise

import pytest

from deploy_tools import land_replay
from deploy_tools.land_lib.sim import records, simulator
from deploy_tools.land_lib.transitions import transition_line
from lib.exit_codes import TEMP_FAIL

TICKETS = simulator.POLICIES[0]
RACE = next(p for p in simulator.POLICIES if not p.tickets)


def _landing(pr: str, *steps: tuple[str, float], host: str = "daniel-box") -> list[str]:
    """The journal lines of one landing that moves through `steps`, each a state and its time."""
    moves = pairwise([("", steps[0][1]), *steps])
    return [
        f"{at:.6f} {host} landing-annotation[1]: "
        + transition_line(pr, before, after, at, "")
        for (before, _), (after, at) in moves
    ]


def _held(pr: str, asked: float, taken: float, released: float) -> list[str]:
    """A landing with a green head: it waits, takes the turn and merges, with no run in it."""
    return _landing(
        pr,
        ("armed", asked - 1),
        ("queued", asked),
        ("holding", taken),
        ("merging", released - 5),
        ("merged", released),
    )


def _draft(pr: str, asked: float, taken: float, released: float) -> list[str]:
    """A landing that runs its draft's CI in the turn, then merges."""
    return _landing(
        pr,
        ("armed", asked - 1),
        ("queued", asked),
        ("holding", taken),
        ("testing", taken + 5),
        ("merging", released - 10),
        ("merged", released),
    )


# 10001 holds the turn until 300. 10002 asked first of the other two, and 10003's poll comes
# first after the release, at 305.
THREE = [
    *_draft("10001", 0, 0, 300),
    *_held("10002", 20, 320, 330),
    *_held("10003", 35, 335, 345),
]


def _takes(
    lines: list[str], policy: simulator.Policy
) -> list[tuple[str, float, tuple[str, ...]]]:
    day = simulator.replay(records.landings(lines, -10, 10_000), policy)
    return [(t.pr, t.taken, t.stacked) for t in day.takes]


def test_tickets_grant_the_turn_to_the_oldest_waiting_ticket():
    assert _takes(THREE, TICKETS) == [
        ("10001", 0, ()),
        ("10002", 320, ()),
        ("10003", 335, ()),
    ]


def test_the_race_grants_the_turn_to_the_first_poll_after_a_release():
    assert _takes(THREE, RACE) == [
        ("10001", 0, ()),
        ("10003", 305, ()),
        ("10002", 320, ()),
    ]


def test_a_pushed_grant_takes_the_turn_at_the_release_itself():
    pushed = next(p for p in simulator.POLICIES if p.pushed)
    assert _takes(THREE, pushed) == [
        ("10001", 0, ()),
        ("10002", 300, ()),
        ("10003", 310, ()),
    ]


def test_a_pipelined_holder_takes_the_turn_during_a_run_and_merges_after_it():
    pipelined = next(p for p in simulator.POLICIES if p.depth > 1)
    day = simulator.replay(records.landings(THREE, -10, 10_000), pipelined)
    assert [(t.pr, t.taken, t.released) for t in day.takes] == [
        ("10001", 0, 300),
        ("10002", 20, 310),
        ("10003", 305, 320),
    ]
    assert [merged for _, merged in day.merged] == [300, 310, 320]


def test_a_replay_under_the_policy_that_ran_reproduces_the_recorded_turn_wait():
    landings = records.landings(THREE, -10, 10_000)
    record = simulator.figures(simulator.recorded(landings))
    again = simulator.figures(simulator.replay(landings, TICKETS))
    assert (record.turn_wait_s, again.turn_wait_s) == (600, 600)
    assert again.reproduces(record)


def test_a_turn_wait_past_the_tolerance_does_not_reproduce():
    landings = records.landings(THREE, -10, 10_000)
    record = simulator.figures(simulator.recorded(landings))
    off = replace(record, turn_wait_s=700)
    assert not off.reproduces(record)


# 10010 holds until 100 with a green head; three drafts wait behind it.
DRAFTS = [
    *_held("10010", 0, 0, 100),
    *_draft("10011", 10, 100, 400),
    *_draft("10012", 20, 410, 700),
    *_draft("10013", 30, 710, 1000),
]


def test_a_holder_stacks_the_waiting_drafts_up_to_the_policys_batch():
    two = simulator.Policy("tickets-2", max_stacked=2)
    assert _takes(DRAFTS, TICKETS)[1] == ("10011", 100, ("10012", "10013"))
    assert _takes(DRAFTS, two)[1:] == [("10011", 100, ("10012",)), ("10013", 420, ())]


def test_a_query_that_fills_lokis_limit_is_refused():
    since = datetime(2026, 11, 28, tzinfo=UTC)
    full = ["x"] * land_replay.LIMIT
    with pytest.raises(SystemExit) as stopped:
        land_replay.read_lines(since, since, lambda start, end: full)
    assert stopped.value.code == TEMP_FAIL
    short = land_replay.read_lines(since, since, lambda start, end: full[1:])
    assert len(short) == land_replay.LIMIT - 1
