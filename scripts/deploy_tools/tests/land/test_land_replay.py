"""The replay simulator, over journal lines as `transitions.py` and `ledger.py` write them.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay.py
"""

import json
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise

import pytest

from deploy_tools import land_replay
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.ledger import Ledger, annotation_line
from deploy_tools.land_lib.sim import figures, records, simulator
from deploy_tools.land_lib.transitions import transition_line
from lib.exit_codes import FAILED, OK, TEMP_FAIL

TICKETS = simulator.POLICIES[0]
RACE = next(p for p in simulator.POLICIES if not p.tickets)
SERIAL_LAST = next(p for p in simulator.POLICIES if p.serial_last)


def _landing(
    pr: str,
    *steps: tuple[str, float],
    host: str = "daniel-box",
    kind: Kind | None = None,
) -> list[str]:
    """The journal lines of one landing that moves through `steps`, each a state and its time.

    `kind` goes on each line into Queued, as a landing names it.
    """
    moves = pairwise([("", steps[0][1]), *steps])
    return [
        f"{at:.6f} {host} landing-annotation[1]: "
        + transition_line(
            pr, before, after, at, "", kind if after == "queued" else None
        )
        for (before, _), (after, at) in moves
    ]


def _held(
    pr: str, asked: float, taken: float, released: float, kind: Kind | None = None
) -> list[str]:
    """A landing with a green head: it waits, takes the turn and merges, with no run in it."""
    return _landing(
        pr,
        ("armed", asked - 1),
        ("queued", asked),
        ("holding", taken),
        ("merging", released - 5),
        ("merged", released),
        ("resolving", released),
        ("verdict", released + 60),
        kind=kind,
    )


def _draft(
    pr: str, asked: float, taken: float, released: float, kind: Kind | None = None
) -> list[str]:
    """A landing that runs its draft's CI in the turn, then merges."""
    return _landing(
        pr,
        ("armed", asked - 1),
        ("queued", asked),
        ("holding", taken),
        ("testing", taken + 5),
        ("merging", released - 10),
        ("merged", released),
        ("resolving", released),
        ("verdict", released + 60),
        kind=kind,
    )


def _ledger(pr: str, released: float, turn_wait: int) -> str:
    """The Landings ledger line of a landing above, logged a second after its verdict."""
    line = annotation_line(Ledger(pr=pr, t_start=0.0, turn_wait=turn_wait), 0, 100.0)
    return f"{released + 61:.6f} daniel-box landing-annotation[2]: {line}"


# 10001 holds the turn until 300. 10002 asked first of the other two, and 10003's poll comes
# first after the release, at 305.
THREE = [
    *_draft("10001", 0, 0, 300),
    *_held("10002", 20, 320, 330),
    *_held("10003", 35, 335, 345),
]
# What each of THREE's ledger lines recorded: the polls 10002 and 10003 each waited.
LEDGERED = [
    *THREE,
    _ledger("10001", 300, 0),
    _ledger("10002", 330, 300),
    _ledger("10003", 345, 300),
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


PIPELINED = next(p for p in simulator.POLICIES if p.depth > 1 and not p.capped)
CAPPED = next(p for p in simulator.POLICIES if p.capped)
# 10001's run starts at 5 and it merges at 300. The draft 10002 asks at 20 and holds for 300 s.
TWO_DRAFTS = [*_draft("10001", 0, 0, 300), *_draft("10002", 20, 320, 620)]


def _held_from(
    lines: list[str],
    policy: simulator.Policy,
    actions: tuple[simulator.ActionsRun, ...] = (),
) -> list[tuple]:
    day = simulator.replay(records.landings(lines, -10, 10_000), policy, actions)
    return [(t.pr, t.taken, t.released) for t in day.takes]


def test_a_draft_starts_its_run_under_the_next_grant_and_merges_after_the_holder():
    assert _held_from(TWO_DRAFTS, TICKETS)[1] == ("10002", 320, 620)
    assert _held_from(TWO_DRAFTS, PIPELINED) == [("10001", 0, 300), ("10002", 20, 320)]


def test_a_landing_under_the_next_grant_waits_until_the_holder_gives_the_turn_back():
    # 10002 takes the `next` grant at 20, 10001 releases at 300, and 10002's poll at 320
    # takes the turn: ten polls of 30 s.
    day = simulator.replay(records.landings(TWO_DRAFTS, -10, 10_000), PIPELINED)
    assert day.waits == (0, 300)


def test_under_the_job_cap_the_next_grant_waits_for_the_holders_run_to_shed_its_jobs():
    # 10002 polls every 30 s from 20. At 230 the run ahead is 225 s old and holds 5 jobs,
    # the first poll at which a run's peak fits beside it under the cap.
    assert _held_from(TWO_DRAFTS, CAPPED)[1] == ("10002", 230, 530)


def test_another_workflows_young_run_counts_as_a_peak_against_the_next_grant():
    # A run of another branch starts at 200: from 230 to 350 it counts as a peak, and by then
    # 10002 has taken the turn the holder freed at 300.
    young = simulator.ActionsRun(200, 400, ci=False)
    assert _held_from(TWO_DRAFTS, CAPPED, (young,))[1] == ("10002", 320, 620)


def test_a_run_that_ended_before_the_grant_leaves_it_where_it_was():
    done = simulator.ActionsRun(20, 200, ci=True)
    assert _held_from(TWO_DRAFTS, CAPPED, (done,))[1] == ("10002", 230, 530)


# 10000 holds the turn until 100. 10001 then holds it for its draft, merges at 300, and
# merges the members 10002 and 10003 until it leaves Merged at 420: 60 s for each member.
STACKED = [
    *_held("10000", 0, 0, 100),
    *_landing(
        "10001",
        ("armed", 9),
        ("queued", 10),
        ("holding", 100),
        ("testing", 105),
        ("merging", 290),
        ("merged", 300),
        ("resolving", 420),
        ("verdict", 480),
    ),
    *_landing("10002", ("armed", 19), ("queued", 20), ("merged", 360)),
    *_landing("10003", ("armed", 24), ("queued", 25), ("merged", 420)),
]


def test_a_holders_hold_ends_at_its_merge_and_its_members_merging_is_kept_apart():
    holder = records.landings(STACKED, -10, 10_000)[1]
    assert [(a.held, a.merging_members, a.merged) for a in holder.asks] == [
        (200, 120, True)
    ]


def test_a_replayed_holder_keeps_the_turn_for_each_member_its_batch_stacks():
    landings = records.landings(STACKED, -10, 10_000)
    stacked = simulator.replay(landings, TICKETS).takes[1]
    assert (stacked.pr, stacked.released, stacked.stacked) == (
        "10001",
        420,
        ("10002", "10003"),
    )
    pair = simulator.replay(landings, replace(TICKETS, max_stacked=2)).takes[1]
    assert (pair.pr, pair.released, pair.stacked) == ("10001", 360, ("10002",))


def test_a_wait_under_the_next_grant_reads_as_one_ask_of_a_draft():
    lines = _landing(
        "10002",
        ("armed", 19),
        ("queued", 20),
        ("ahead", 50),
        ("holding", 320),
        ("merging", 610),
        ("merged", 620),
        ("resolving", 620),
        ("verdict", 680),
    )
    (landing,) = records.landings(lines, -10, 10_000)
    (ask,) = landing.asks
    assert (ask.asked, ask.queued, ask.held, ask.draft) == (20, 300, 300, True)


def test_a_wait_that_drops_its_run_under_the_next_grant_reads_as_one_ask():
    lines = _landing(
        "10002",
        ("armed", 19),
        ("queued", 20),
        ("ahead", 50),
        ("queued", 140),
        ("holding", 320),
        ("merging", 610),
        ("merged", 620),
        ("resolving", 620),
        ("verdict", 680),
    )
    (landing,) = records.landings(lines, -10, 10_000)
    (ask,) = landing.asks
    assert (ask.asked, ask.queued, ask.draft) == (20, 300, True)


def test_a_green_head_is_granted_no_run_before_its_turn():
    assert _held_from(THREE, PIPELINED) == _held_from(THREE, TICKETS)


def _check(lines: list[str]) -> figures.Check:
    landings = records.landings(lines, -10, 10_000)
    return figures.check(landings, simulator.replay(landings, TICKETS))


def test_a_replay_under_the_policy_that_ran_reproduces_the_ledgers_turn_wait():
    held = _check(LEDGERED)
    assert held == figures.Check(landings=3, replayed_s=600, ledger_s=600)
    assert held.reproduces


def test_a_ledger_past_the_tolerance_does_not_reproduce():
    lines = [*THREE, _ledger("10002", 330, 600), _ledger("10003", 345, 600)]
    held = _check(lines)
    assert held == figures.Check(landings=2, replayed_s=600, ledger_s=1200)
    assert not held.reproduces


def test_a_landing_with_no_ledger_line_counts_on_neither_side():
    assert _check(LEDGERED[:-1]) == figures.Check(2, 300, 300)
    assert not _check(THREE).reproduces


# 10005 waits behind 10001 from 20 to 320 and hands off; only its continuation logs a ledger line.
HANDED_OVER = [
    *_landing(
        "10005", ("armed", 19), ("queued", 20), ("holding", 320), ("handed-off", 321)
    ),
    *_landing(
        "10005",
        ("armed", 322),
        ("testing", 325),
        ("merging", 590),
        ("merged", 600),
        ("resolving", 600),
        ("verdict", 660),
    ),
]
GRADED_FRESH = [
    *_landing(
        "10005",
        ("armed", 19),
        ("queued", 20),
        ("holding", 320),
        ("merging", 590),
        ("merged", 600),
        ("resolving", 600),
        ("handed-off", 602),
    ),
    *_landing("10005", ("resolving", 603), ("master-ci", 640), ("verdict", 660)),
]


@pytest.mark.parametrize("handed", [HANDED_OVER, GRADED_FRESH], ids=["turn", "grading"])
def test_a_handed_off_landing_counts_the_turn_wait_its_continuation_logged(handed):
    lines = [*_draft("10001", 0, 0, 300), *handed, _ledger("10005", 600, 300)]
    landing = records.landings(lines, -10, 10_000)[1]
    (ask,) = landing.asks
    assert (ask.queued, ask.held, ask.merged) == (300, 280, True)
    assert _check(lines) == figures.Check(landings=1, replayed_s=300, ledger_s=300)


def test_the_figures_of_a_replay_and_of_its_record():
    landings = records.landings(THREE, -10, 10_000)
    want = figures.Figures(
        policy=TICKETS.name,
        turn_wait_s=600,
        wait_p50_s=300,
        wait_p90_s=300,
        wait_max_s=300,
        to_merge_p50_s=310,
        to_merge_p90_s=310,
        merges=3,
        merges_per_h=31.3,
        peak_jobs=queue_machine.RUN_PEAK_JOBS,
        poll_gap_s=25,
    )
    assert figures.figures(simulator.replay(landings, TICKETS)) == want
    assert figures.figures(simulator.recorded(landings)) == replace(
        want, policy="recorded"
    )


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


def test_a_landing_has_the_kind_its_queued_line_names_and_other_when_none_does():
    lines = [*_held("10010", 0, 0, 100, Kind.K8S), *_held("10011", 10, 100, 130)]
    assert [la.kind for la in records.landings(lines, -10, 10_000)] == [
        Kind.K8S,
        Kind.OTHER,
    ]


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


WINDOW = ["--since", "1969-12-31T23:00", "--until", "1970-01-01T01:00"]


def _no_runs(start: datetime, end: datetime) -> list[str]:
    return []


def test_the_tool_prints_the_check_and_every_policys_figures_as_json(capsys):
    assert (
        land_replay.main([*WINDOW, "--json"], lambda start, end: LEDGERED, _no_runs)
        == OK
    )
    printed = json.loads(capsys.readouterr().out)
    assert printed["reproduces"] is True
    assert printed["check"] == {"landings": 3, "replayed_s": 600, "ledger_s": 600}
    assert [row["policy"] for row in printed["rows"]] == [
        "recorded",
        *(p.name for p in simulator.POLICIES),
    ]


def test_the_tool_leads_with_the_check_and_exits_1_when_the_ledger_disagrees(capsys):
    lines = [*THREE, _ledger("10002", 330, 900), _ledger("10003", 345, 900)]
    assert land_replay.main(WINDOW, lambda start, end: lines, _no_runs) == FAILED
    out = capsys.readouterr().out.splitlines()
    assert "tickets-6 does not reproduce the ledger's turn_wait" in out[0]
    assert "(600 s against 1800 s over 2 landings)" in out[0]
    assert out[2].split() == "recorded 600 300 300 300 310 310 3 31.3 15 25".split()


def test_a_query_that_fills_lokis_limit_is_refused():
    since = datetime(2026, 11, 28, tzinfo=UTC)
    full = ["x"] * land_replay.LIMIT
    with pytest.raises(SystemExit) as stopped:
        land_replay.read_lines(since, since, lambda start, end: full)
    assert stopped.value.code == TEMP_FAIL
    short = land_replay.read_lines(since, since, lambda start, end: full[1:])
    assert len(short) == land_replay.LIMIT - 1


def test_a_loki_response_that_is_not_an_object_is_an_error_not_an_empty_window():
    with pytest.raises(ValueError, match=r"Loki response: expected a JSON object"):
        land_replay.loki_lines([])
    assert land_replay.loki_lines({"data": None}) == []
