"""The replay of serial landings: their yields, the serial lock, the drain and the window's start.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_serial.py
"""

import re

import pytest
from test_land_replay import TICKETS, _draft, _held, _landing, _ledger, _takes

from deploy_tools import land_replay
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.ledger import Ledger, annotation_line
from deploy_tools.land_lib.sim import figures, records, simulator
from deploy_tools.land_lib.transitions import serial_released_line, transition_line

SERIAL_LAST = next(p for p in simulator.POLICIES if p.serial_last)


def test_a_holder_stacks_no_serial_draft():
    lines = [
        *_held("10010", 0, 0, 100),
        *_draft("10011", 10, 100, 400),
        *_draft("10012", 20, 410, 700, Kind.SERIAL),
        *_draft("10013", 30, 710, 1000),
    ]
    assert _takes(lines, TICKETS)[1] == ("10011", 100, ("10013",))


# 10010 holds until 100. The serial 10021 asks before the green head 10022 does.
SERIAL_FIRST = [
    *_held("10010", 0, 0, 100),
    *_held("10021", 10, 100, 130, Kind.SERIAL),
    *_held("10022", 20, 130, 160),
]


def test_serial_last_takes_a_serial_pr_after_the_landings_that_asked_behind_it():
    assert [pr for pr, _, _ in _takes(SERIAL_FIRST, TICKETS)] == [
        "10010",
        "10021",
        "10022",
    ]
    assert _takes(SERIAL_FIRST, SERIAL_LAST)[1:] == [
        ("10022", 110, ()),
        ("10021", 160, ()),
    ]


def test_a_serial_pr_yields_to_a_draft_where_schedule_bars_its_merge():
    # 10021 yielded to the draft 10022 at 105 and asked again at 400: the replay drops that
    # ask, gives the turn back at its own take at 100, and asks again once the line is empty.
    lines = [
        *_held("10010", 0, 0, 100),
        *_landing(
            "10021",
            ("armed", 9),
            ("queued", 10),
            ("holding", 100),
            ("yielded", 105),
            ("queued", 400),
            ("holding", 400),
            ("merging", 425),
            ("merged", 430),
            ("resolving", 430),
            ("verdict", 490),
            kind=Kind.SERIAL,
        ),
        *_draft("10022", 20, 105, 400),
    ]
    assert [(pr, taken) for pr, taken, _ in _takes(lines, TICKETS)] == [
        ("10010", 0),
        ("10022", 110),
        ("10021", 430),
    ]


def _released(pr: str, at: float) -> str:
    """The line of a landing of `pr` that gave the serial lock up at `at`."""
    return f"{at:.6f} daniel-box landing-annotation[1]: {serial_released_line(pr, at)}"


def _behind_a_serial_landing(kind: Kind) -> list[str]:
    """The serial landing 10031, and 10032 of `kind`, which yielded while 10031 ran.

    10031 merges at 100 and reaches its verdict at 160. 10032 took the turn at 100, yielded
    at 105 and asked again at 165.
    """
    return [
        *_held("10031", 0, 0, 100, Kind.SERIAL),
        *_landing(
            "10032",
            ("armed", 19),
            ("queued", 20),
            ("holding", 100),
            ("yielded", 105),
            ("queued", 165),
            ("holding", 165),
            ("merging", 175),
            ("merged", 180),
            ("resolving", 180),
            ("verdict", 240),
            kind=kind,
        ),
    ]


@pytest.mark.parametrize("policy", simulator.POLICIES, ids=lambda p: p.name)
def test_a_k8s_pr_takes_the_turn_only_once_a_merged_serial_landing_reaches_its_verdict(
    policy,
):
    lines = _behind_a_serial_landing(Kind.K8S)
    takes = [taken for pr, taken, _ in _takes(lines, policy) if pr == "10032"]
    assert len(takes) == 1
    assert takes[0] >= 160


def test_a_landing_rejoins_at_the_polls_its_record_shows_after_a_serial_verdict():
    # 10031's verdict comes at 160. The k8s 10032 rejoined at 175 and the serial 10033 at
    # 172, so 10033 took the serial lock first and 10032 waits out its verdict at 260.
    lines = [
        *_held("10031", 0, 0, 100, Kind.SERIAL),
        *_landing(
            "10032",
            ("armed", 19),
            ("queued", 20),
            ("holding", 100),
            ("yielded", 105),
            ("queued", 175),
            ("holding", 175),
            ("verdict", 180),
            kind=Kind.K8S,
        ),
        *_landing(
            "10033",
            ("armed", 140),
            ("queued", 141),
            ("holding", 141),
            ("yielded", 142),
            ("queued", 172),
            ("holding", 172),
            ("merging", 195),
            ("merged", 200),
            ("resolving", 200),
            ("verdict", 260),
            kind=Kind.SERIAL,
        ),
    ]
    takes = [(pr, taken) for pr, taken, _ in _takes(lines, TICKETS) if pr != "10031"]
    assert takes == [("10033", 172), ("10032", 265)]


@pytest.mark.parametrize(
    "release", [[_released("10031", 160.5)], []], ids=["logged", "unlogged"]
)
def test_a_poll_just_past_a_serial_verdict_finds_the_serial_lock_still_held(release):
    # 10031's verdict comes at 160, and it gives the serial lock up a moment later. The k8s
    # 10032's poll at 160.2 found the lock held, so it rejoined at 190.2, behind 10033's
    # rejoin at 172, and took the turn at its first poll after 10033 merged at 300.
    lines = [
        *_held("10031", 0, 0, 100, Kind.SERIAL),
        *release,
        *_landing(
            "10032",
            ("armed", 19),
            ("queued", 20),
            ("holding", 100),
            ("yielded", 100.2),
            ("queued", 190.2),
            ("holding", 305),
            ("merging", 310),
            ("merged", 315),
            ("resolving", 315),
            ("verdict", 375),
            kind=Kind.K8S,
        ),
        *_landing(
            "10033",
            ("armed", 140),
            ("queued", 141),
            ("holding", 141),
            ("yielded", 142),
            ("queued", 172),
            ("holding", 172),
            ("merging", 295),
            ("merged", 300),
            ("resolving", 300),
            ("verdict", 360),
            kind=Kind.OTHER,
        ),
    ]
    takes = [(pr, taken) for pr, taken, _ in _takes(lines, TICKETS) if pr != "10031"]
    assert takes == [("10033", 172), ("10032", pytest.approx(310.2))]


def test_the_loki_query_admits_the_release_line_beside_the_lines_the_records_read():
    (pattern,) = re.findall(r'\|~ "([^"]*)"', land_replay.LOGQL)
    lines = [
        transition_line("10001", "", "armed", 0.0, ""),
        serial_released_line("10001", 0.0),
        annotation_line(Ledger(pr="10001", t_start=0.0), 0, 1.0),
    ]
    assert [line for line in lines if not re.search(pattern, line)] == []


def test_the_serial_lock_lets_a_quiet_pr_merge_while_a_k8s_pr_waits_for_the_verdict():
    # The quiet 10033 asks behind the k8s 10032 and merges at 120, inside 10031's span.
    lines = [
        *_behind_a_serial_landing(Kind.K8S),
        *_held("10033", 25, 110, 120, Kind.QUIET),
    ]
    takes = _takes(lines, TICKETS)
    quiet = [taken for pr, taken, _ in takes if pr == "10033"]
    k8s = [taken for pr, taken, _ in takes if pr == "10032"]
    assert max(quiet) < 160 <= min(k8s)


@pytest.mark.parametrize("policy", simulator.POLICIES, ids=lambda p: p.name)
def test_a_serial_pr_merges_only_once_a_landing_past_its_merge_reaches_its_verdict(
    policy,
):
    # The k8s 10041 merges at 100 and reaches its verdict at 160. The serial 10042 takes the
    # turn at 110, and the green head 10043 asks behind it.
    lines = [
        *_held("10041", 0, 0, 100, Kind.K8S),
        *_held("10042", 110, 110, 120, Kind.SERIAL),
        *_held("10043", 115, 120, 130),
    ]
    day = simulator.replay(records.landings(lines, -10, 10_000), policy)
    serial = next(t for t in day.takes if t.pr == "10042")
    behind = next(t for t in day.takes if t.pr == "10043")
    assert (serial.taken, serial.released) == (110, 160)
    assert behind.taken >= 160


def test_a_serial_pr_barred_past_drain_s_gives_the_turn_back_unmerged():
    # The k8s 10044 merges at 100 and reaches its verdict past DRAIN_S. The serial 10045 is
    # ready to merge at 120, and the green head 10046 asks behind it.
    verdict = 100 + queue_machine.DRAIN_S + 600
    lines = [
        *_landing(
            "10044",
            ("armed", -1),
            ("queued", 0),
            ("holding", 0),
            ("merging", 95),
            ("merged", 100),
            ("resolving", 100),
            ("verdict", verdict),
            kind=Kind.K8S,
        ),
        *_held("10045", 110, 110, 120, Kind.SERIAL),
        *_held("10046", 115, 120, 130),
    ]
    day = simulator.replay(records.landings(lines, -10, 100_000), TICKETS)
    serial = next(t for t in day.takes if t.pr == "10045")
    assert serial.released == 120 + queue_machine.DRAIN_S
    assert len(day.merged) == 2
    assert next(t for t in day.takes if t.pr == "10046").taken >= serial.released


def test_a_serial_pr_that_drained_in_two_asks_replays_each_hold_less_its_own_drain():
    # The k8s 10047 merges at 100 and reaches its verdict at 160. The serial 10048 held the
    # turn from 110 to 200 and drained 60 s of it, then from 230 to its merge at 330 and
    # drained 40 s of that.
    lines = [
        *_held("10047", 0, 0, 100, Kind.K8S),
        *_landing(
            "10048",
            ("armed", 109),
            ("queued", 110),
            ("holding", 110),
            ("yielded", 200, {"drain": 60}),
            ("queued", 230),
            ("holding", 230),
            ("merging", 320),
            ("merged", 330),
            ("resolving", 330, {"drain": 40}),
            ("verdict", 390),
            kind=Kind.SERIAL,
        ),
        _ledger("10048", 330, 0, drain_wait=100),
    ]
    landings = records.landings(lines, -10, 10_000)
    assert [(a.held, a.drain_wait) for a in landings[1].asks] == [(90, 60), (100, 40)]
    day = simulator.replay(landings, TICKETS)
    serial = next(t for t in day.takes if t.pr == "10048")
    assert (serial.taken, serial.released) == (110, 110 + 100 - 40)


def test_a_serial_hold_the_replay_serves_no_drain_for_keeps_its_recorded_drain():
    # The serial 10049 waited 150 s of its hold for verdicts and was refused unmerged.
    lines = _landing(
        "10049",
        ("armed", 9),
        ("queued", 10),
        ("holding", 10),
        ("verdict", 200, {"drain": 150}),
        kind=Kind.SERIAL,
    )
    (take,) = simulator.replay(records.landings(lines, -10, 10_000), TICKETS).takes
    assert (take.taken, take.released) == (10, 200)


def test_a_serial_landing_from_before_the_window_bars_its_first_landing():
    # 10031 started before the window opens at 10; 10032 started inside it.
    lines = [*_behind_a_serial_landing(Kind.K8S), _ledger("10032", 180, 90)]
    landings = records.landings(lines, 10, 10_000)
    assert [(la.pr, la.context) for la in landings] == [
        ("10031", True),
        ("10032", False),
    ]
    day = simulator.replay(landings, TICKETS)
    [take] = day.takes
    assert (take.pr, take.taken >= 160) == ("10032", True)
    assert figures.check(landings, day) == figures.Check(1, 90, 90)


def test_a_landing_from_before_the_window_runs_no_ci_the_window_counts():
    # 10061 started before the window opens at 10 and runs its draft from 5 to 290.
    lines = [*_draft("10061", 0, 0, 300), *_held("10062", 20, 300, 310)]
    day = simulator.replay(records.landings(lines, 10, 10_000), TICKETS)
    assert day.runs == ()
    assert figures.figures(day).peak_jobs == 0
