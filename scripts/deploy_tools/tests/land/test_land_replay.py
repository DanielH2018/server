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
from deploy_tools.land_lib.sim import figures, jobs, records, simulator, waiters
from deploy_tools.land_lib.transitions import transition_line
from lib.exit_codes import FAILED, OK, TEMP_FAIL

TICKETS = simulator.POLICIES[0]
RACE = next(p for p in simulator.POLICIES if not p.tickets)


def _landing(
    pr: str,
    *steps: tuple[str, float] | tuple[str, float, dict],
    host: str = "daniel-box",
    kind: Kind | None = None,
    draft: bool | None = None,
) -> list[str]:
    """The journal lines of one landing that moves through `steps`, each a state and its time.

    `kind` and `draft` go on each line into Queued, as a landing names them. A step's third
    item holds the `drain` or `tip` its line names.
    """
    moves = pairwise([("", steps[0][1]), *steps])
    return [
        f"{at:.6f} {host} landing-annotation[1]: "
        + transition_line(
            pr,
            before,
            after,
            at,
            "",
            *((kind, draft) if after == "queued" else (None, None)),
            **(named[0] if named else {}),
        )
        for (before, *_), (after, at, *named) in moves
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
        draft=False,
    )


def _draft(
    pr: str,
    asked: float,
    taken: float,
    released: float,
    kind: Kind | None = None,
    draft: bool = True,
    tip: bool | None = None,
) -> list[str]:
    """A landing that runs its head's CI in the turn, then merges.

    `draft` is whether it stood in the line with a draft's head; a ready PR whose head has
    no CI run stands with none. `tip` is whether its line into Testing says it published
    the tip that run tests; None names nothing.
    """
    return _landing(
        pr,
        ("armed", asked - 1),
        ("queued", asked),
        ("holding", taken),
        ("testing", taken + 5, {"tip": tip}),
        ("merging", released - 10),
        ("merged", released),
        ("resolving", released),
        ("verdict", released + 60),
        kind=kind,
        draft=draft,
    )


def _ledger(pr: str, released: float, turn_wait: int, drain_wait: int = 0) -> str:
    """The Landings ledger line of a landing above, logged a second after its verdict."""
    ledger = Ledger(pr=pr, t_start=0.0, turn_wait=turn_wait, drain_wait=drain_wait)
    line = annotation_line(ledger, 0, 100.0)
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
    lines: list[str], policy: waiters.Policy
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
    policy: waiters.Policy,
    actions: tuple[jobs.ActionsRun, ...] = (),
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
    young = jobs.ActionsRun(200, 400, ci=False)
    assert _held_from(TWO_DRAFTS, CAPPED, (young,))[1] == ("10002", 320, 620)


def test_a_run_that_ended_before_the_grant_leaves_it_where_it_was():
    done = jobs.ActionsRun(20, 200, ci=True)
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


def test_an_older_draft_that_lands_alone_withholds_the_next_grant_from_a_younger_one():
    # 10002 lands alone, so it holds no `next` grant, and its older ticket withholds the
    # grant from 10003 until 10002 takes the turn at its poll at 320.
    lines = [
        *_draft("10001", 0, 0, 300),
        *_draft("10002", 20, 320, 620, kind=Kind.UNREAD),
        *_draft("10003", 40, 640, 940, kind=Kind.K8S),
    ]
    assert [pr for pr, _, _ in _held_from(lines, PIPELINED)] == [
        "10001",
        "10002",
        "10003",
    ]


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


def test_a_serial_hold_replays_less_the_drain_its_ledger_recorded_plus_the_replayed_drain():
    # The k8s 10041 merges at 100 and reaches its verdict at 160. The serial 10042 took the
    # turn at 110 and held it 190 s, 150 of them waiting live for verdicts.
    lines = [
        *_held("10041", 0, 0, 100, Kind.K8S),
        *_held("10042", 110, 110, 300, Kind.SERIAL),
        _ledger("10042", 300, 0, drain_wait=150),
    ]
    day = simulator.replay(records.landings(lines, -10, 10_000), TICKETS)
    serial = next(t for t in day.takes if t.pr == "10042")
    replayed_drain = 160 - (110 + 190 - 150)
    assert serial.released == 110 + 190 - 150 + replayed_drain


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
    assert figures.figures(figures.recorded(landings)) == replace(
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
    two = waiters.Policy("tickets-2", max_stacked=2)
    assert _takes(DRAFTS, TICKETS)[1] == ("10011", 100, ("10012", "10013"))
    assert _takes(DRAFTS, two)[1:] == [("10011", 100, ("10012",)), ("10013", 420, ())]


def test_a_ready_pr_that_runs_its_ci_in_the_turn_is_not_stacked():
    ready = [*DRAFTS[:-16], *_draft("10012", 20, 410, 700, draft=False), *DRAFTS[-8:]]
    assert _takes(ready, TICKETS)[1:3] == [
        ("10011", 100, ("10013",)),
        ("10012", 410, ()),
    ]


def test_no_landing_takes_the_next_grant_on_a_lone_holder_that_published_no_tip():
    unpublished = [*_draft("10001", 0, 0, 300, tip=False), *TWO_DRAFTS[8:]]
    assert _held_from(unpublished, PIPELINED)[1] == ("10002", 320, 620)


def test_a_holder_that_stacks_a_draft_publishes_its_batchs_tip_whatever_its_record_says():
    pairs = replace(PIPELINED, max_stacked=2)
    unpublished = [
        *DRAFTS[:-24],
        *_draft("10011", 10, 100, 400, tip=False),
        *DRAFTS[-16:],
    ]
    assert _held_from(unpublished, pairs) == _held_from(DRAFTS, pairs)


def test_a_queued_line_from_before_the_draft_field_reads_a_run_in_the_turn_as_a_draft():
    old = _landing(
        "10011",
        ("armed", 9),
        ("queued", 10),
        ("holding", 100),
        ("testing", 105),
        ("merging", 390),
        ("merged", 400),
        ("resolving", 400),
    )
    (landing,) = records.landings(old, -10, 10_000)
    assert [(a.draft, a.lead) for a in landing.asks] == [(True, 5)]


def test_a_landing_has_the_kind_its_queued_line_names_and_other_when_none_does():
    lines = [*_held("10010", 0, 0, 100, Kind.K8S), *_held("10011", 10, 100, 130)]
    assert [la.kind for la in records.landings(lines, -10, 10_000)] == [
        Kind.K8S,
        Kind.OTHER,
    ]


def test_the_tool_reads_the_lines_from_tail_s_before_the_window():
    since = datetime(2026, 12, 2, 23, 40, tzinfo=UTC)
    asked = []
    land_replay.read_lines(since, since, lambda start, end: asked.append(start) or [])
    assert asked == [int((since.timestamp() - land_replay.TAIL_S) * 1e9)]


WINDOW = ["--since", "1969-12-31T23:00", "--until", "1970-01-01T01:00"]


def _no_runs(start: datetime, end: datetime) -> list[str]:
    return []


def test_the_tool_prints_the_check_and_every_policys_figures_as_json(capsys):
    assert (
        land_replay.main(
            [*WINDOW, "--ran", "tickets-6", "--json"],
            lambda start, end: LEDGERED,
            _no_runs,
        )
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
    argv = [*WINDOW, "--ran", "tickets-6"]
    assert land_replay.main(argv, lambda start, end: lines, _no_runs) == FAILED
    out = capsys.readouterr().out.splitlines()
    assert "tickets-6 does not reproduce the ledger's turn_wait" in out[0]
    assert "(600 s against 1800 s over 2 landings)" in out[0]
    assert out[2].split() == "recorded 600 300 300 300 310 310 3 31.3 15 25".split()


@pytest.mark.parametrize(
    ("at", "ran"),
    [
        (datetime(2026, 11, 28, 14, 51, tzinfo=UTC), "race-6"),
        (datetime(2026, 11, 28, 14, 52, tzinfo=UTC), "tickets-6"),
        (datetime(2026, 11, 29, 0, 31, tzinfo=UTC), "tickets-6"),
        (datetime(2026, 11, 29, 0, 32, tzinfo=UTC), "pipelined-capped-6"),
    ],
)
def test_the_policy_served_at_a_time_is_the_one_that_merged_last_before_it(at, ran):
    assert land_replay.served(at) == ran


def test_ran_defaults_to_the_policy_that_served_the_queue_at_since(capsys):
    land_replay.main([*WINDOW, "--json"], lambda start, end: LEDGERED, _no_runs)
    assert json.loads(capsys.readouterr().out)["ran"] == "race-6"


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
