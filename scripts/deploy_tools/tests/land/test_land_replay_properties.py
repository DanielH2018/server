"""Properties of the asks the replay reads and serves, over generated records.

A serial PR's asks that ended in a yield join the ask after them, because the replay asks
`schedule` for the yield itself. Whatever the yields, the landing keeps an ask that starts
where its first one did and ends as its last one did, and every policy replays it. Whatever
landings run before it, a serial PR merges while no other landing is past its merge, and one
that gives up its wait for their verdicts after `queue_machine.DRAIN_S` merges nothing.
A landing that started before the window changes no other landing's replay, and none of its
own takes or waits count.
A holder that merged its PR keeps the turn in Merged while it merges its batch's members.
Its hold ends at its own merge, and the time in Merged is kept apart from it, whatever the
members' merge times.
A landing's turn wait runs to its first poll after the holder ahead of it gives the turn back,
whether it took the turn or the `next` grant under a pipelined policy. Under the job cap, no
landing takes the `next` grant while another workflow's run is young enough to count as a
peak.
No wait for the turn replays past `merge_timeout`, in the line, as a stacked draft or under
the `next` grant. A landing under the `next` grant whose holder outlasts its timeout runs
its batch in Ahead until the timeout. A landing that went on without the turn reads as
merged when it merged after, and no holder stacks it unless it stood with a draft.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_properties.py
"""

import math
from dataclasses import replace
from itertools import pairwise

from hypothesis import example, given
from hypothesis import strategies as st
from test_land_replay import _held, _landing, _ledger

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.sim import jobs, records, simulator
from deploy_tools.land_lib.sim.records import Ask, Landing
from deploy_tools.land_lib.transitions import transition_line


@st.composite
def _serial_landing(draw: st.DrawFn) -> Landing:
    asks, at = [], 0.0
    for _ in range(draw(st.integers(1, 5))):
        gap = float(draw(st.integers(0, 600))) if asks else 0.0
        at += gap
        held = float(draw(st.integers(1, 300)))
        yielded = draw(st.booleans())
        merged = not yielded and draw(st.booleans())
        asks.append(Ask(at, 0.0, gap, held, merged=merged, yielded=yielded))
        at += held
    return Landing("daniel-box", "10021", tuple(asks), kind=Kind.SERIAL)


TWO_YIELDS = Landing(
    "daniel-box",
    "10021",
    (Ask(10, 0, 0, 5, yielded=True), Ask(400, 0, 295, 5, yielded=True)),
    kind=Kind.SERIAL,
)


@given(_serial_landing())
@example(TWO_YIELDS)
def test_a_serial_landing_keeps_an_ask_from_its_first_to_its_last(landing):
    asks = simulator._replayed_asks(landing, ())
    assert asks, landing
    assert asks[0].asked == landing.asks[0].asked
    assert (asks[-1].held, asks[-1].merged) == (
        landing.asks[-1].held,
        landing.asks[-1].merged,
    )


@given(_serial_landing())
@example(TWO_YIELDS)
def test_every_policy_replays_a_serial_landing_whatever_its_yields(landing):
    for policy in simulator.POLICIES:
        day = simulator.replay([landing], policy)
        assert len(day.waits) == 1, policy.name


@st.composite
def _serial_among_merges(draw: st.DrawFn) -> list[Landing]:
    landings = []
    for at in range(draw(st.integers(1, 4))):
        asked = float(draw(st.integers(0, 600)))
        held = float(draw(st.integers(1, 300)))
        to_verdict = float(draw(st.integers(1, 2 * queue_machine.DRAIN_S)))
        kind = Kind.SERIAL if at == 0 else draw(st.sampled_from([Kind.K8S, Kind.OTHER]))
        ask = Ask(asked, 0.0, 0.0, held, merged=True)
        landings.append(
            Landing(
                "daniel-box",
                str(10050 + at),
                (ask,),
                kind=kind,
                past_merge=(0.0, to_verdict),
            )
        )
    return landings


def _serial_behind(to_verdict: float) -> list[Landing]:
    """The serial 10050, ready to merge at 120 behind the k8s 10051's merge at 100."""
    return [
        Landing(
            "daniel-box",
            "10050",
            (Ask(110.0, 0.0, 0.0, 10.0, merged=True),),
            kind=Kind.SERIAL,
            past_merge=(0.0, 60.0),
        ),
        Landing(
            "daniel-box",
            "10051",
            (Ask(0.0, 0.0, 0.0, 100.0, merged=True),),
            kind=Kind.K8S,
            past_merge=(0.0, to_verdict),
        ),
    ]


@given(_serial_among_merges())
@example(_serial_behind(queue_machine.DRAIN_S + 600))
def test_a_serial_pr_merges_only_once_no_other_landing_is_past_its_merge(landings):
    to_verdict = {la.pr: la.past_merge[1] for la in landings}
    held = landings[0].asks[0].held
    for policy in simulator.POLICIES:
        day = simulator.replay(landings, policy)
        serial = next(t for t in day.takes if t.pr == "10050")
        spans = [
            (t.released, t.released + to_verdict[t.pr])
            for t in day.takes
            if t.pr != "10050"
        ]
        barred = any(start <= serial.released < end for start, end in spans)
        assert len(day.merged) == len(landings) - barred, policy.name
        if policy.depth == 1:
            in_turn = serial.released - serial.taken
            assert in_turn <= held + queue_machine.DRAIN_S, policy.name


@given(
    net=st.integers(1, 300),
    drain_wait=st.integers(0, 600),
    to_verdict=st.integers(1, queue_machine.DRAIN_S),
)
def test_a_serial_hold_replays_without_the_drain_it_waited_live(
    net, drain_wait, to_verdict
):
    # The k8s 10052 merges at 100. The serial 10053 asks at 110 and held the turn `net`
    # seconds plus the `drain_wait` it waited live for verdicts.
    landings = [
        Landing(
            "daniel-box",
            "10052",
            (Ask(0.0, 0.0, 0.0, 100.0, merged=True),),
            kind=Kind.K8S,
            past_merge=(0.0, float(to_verdict)),
        ),
        Landing(
            "daniel-box",
            "10053",
            (
                Ask(
                    110.0,
                    0.0,
                    0.0,
                    float(net + drain_wait),
                    merged=True,
                    drain_wait=float(drain_wait),
                ),
            ),
            kind=Kind.SERIAL,
            past_merge=(0.0, 60.0),
        ),
    ]
    for policy in simulator.POLICIES:
        day = simulator.replay(landings, policy)
        serial = next(t for t in day.takes if t.pr == "10053")
        assert serial.released == max(serial.taken + net, 100 + to_verdict), policy.name


@given(held=st.integers(1, 300), drain_wait=st.integers(0, 1200))
@example(held=30, drain_wait=120)
def test_a_serial_hold_never_replays_shorter_than_nothing_whatever_drain_its_ledger_sums(
    held, drain_wait
):
    # The ledger sums the drain over every ask, so it can exceed the merging ask's hold.
    lines = [
        *_held("10054", 110, 110, 110 + held, Kind.SERIAL),
        _ledger("10054", 110 + held, 0, drain_wait=drain_wait),
    ]
    [landing] = records.landings(lines, -10, 10_000)
    assert landing.asks[-1].drain_wait == min(drain_wait, held)
    for policy in simulator.POLICIES:
        [take] = simulator.replay([landing], policy).takes
        assert take.released >= take.taken, policy.name


@st.composite
def _with_context(draw: st.DrawFn) -> tuple[list[Landing], int]:
    """Landings of every kind in the order they asked, and how many of the first are context."""
    landings = []
    asked = sorted(draw(st.lists(st.integers(0, 900), min_size=2, max_size=5)))
    for at, first in enumerate(asked):
        held = float(draw(st.integers(1, 300)))
        kind = draw(st.sampled_from([Kind.SERIAL, Kind.K8S, Kind.QUIET, Kind.OTHER]))
        to_verdict = float(draw(st.integers(1, 900)))
        ask = Ask(float(first), 0.0, 0.0, held, merged=True)
        span = (0.0, to_verdict)
        landings.append(
            Landing("daniel-box", str(10070 + at), (ask,), kind=kind, past_merge=span)
        )
    return landings, draw(st.integers(1, len(landings) - 1))


# The serial 10070 started before the window and bars the k8s 10071 until its verdict.
_SERIAL_AT_THE_START = (
    [
        Landing(
            "daniel-box",
            "10070",
            (Ask(0.0, 0.0, 0.0, 100.0, merged=True),),
            kind=Kind.SERIAL,
            past_merge=(0.0, 600.0),
        ),
        Landing(
            "daniel-box",
            "10071",
            (Ask(50.0, 0.0, 0.0, 10.0, merged=True),),
            kind=Kind.K8S,
            past_merge=(0.0, 60.0),
        ),
    ],
    1,
)


@given(_with_context())
@example(_SERIAL_AT_THE_START)
def test_a_landing_before_the_window_bars_the_window_and_counts_in_none_of_it(drawn):
    landings, before = drawn
    marked = [replace(la, context=at < before) for at, la in enumerate(landings)]
    window = {la.pr for la in landings[before:]}
    for policy in simulator.POLICIES:
        whole = simulator.replay(landings, policy)
        day = simulator.replay(marked, policy)
        assert day.waits == whole.waits[before:], policy.name
        assert day.takes == tuple(t for t in whole.takes if t.pr in window)


@st.composite
def _drafts(draw: st.DrawFn) -> list[Landing]:
    """Landings that each run a draft in the turn and merge, so a pipelined policy grants `next`."""
    landings = []
    for at in range(draw(st.integers(2, 5))):
        asked = float(draw(st.integers(0, 600)))
        held = float(draw(st.integers(20, 600)))
        ask = Ask(
            asked, 0.0, held=held, draft=True, merged=True, lead=5.0, testing=held - 10
        )
        landings.append(Landing("daniel-box", str(10060 + at), (ask,)))
    return landings


@given(_drafts())
def test_a_landing_waits_until_the_turn_ahead_of_it_is_given_back(landings):
    asked = {la.pr: la.asks[0].asked for la in landings}
    for policy in simulator.POLICIES:
        if policy.pushed:
            continue
        day = simulator.replay(landings, policy)
        waits = dict(zip(asked, day.waits, strict=True))
        stacked = {pr for t in day.takes for pr in t.stacked}
        given_back = -math.inf
        for take in day.takes:
            if take.pr not in stacked:
                start = max(take.taken, given_back)
                polls = math.ceil((start - take.asked) / MERGE_POLL_S)
                assert waits[take.pr] == polls * MERGE_POLL_S, policy.name
            given_back = max(given_back, take.released)


def _lines(pr: str, steps: list[tuple[str, float]]) -> list[str]:
    moves = pairwise([("", steps[0][1]), *steps])
    return [
        f"{at:.6f} daniel-box landing-annotation[1]: "
        + transition_line(pr, before, after, at, "", None)
        for (before, _), (after, at) in moves
    ]


@st.composite
def _batch(
    draw: st.DrawFn,
) -> tuple[list[str], tuple[float, float], list[tuple[float, float]]]:
    """A holder's and its members' lines, its hold and time in Merged, each member's ask and merge."""
    taken = float(draw(st.integers(0, 600)))
    tested = draw(st.booleans())
    merged = taken + draw(st.integers(10, 900))
    out = merged + draw(st.integers(1, 900))
    steps = [("armed", -1.0), ("queued", 0.0), ("holding", taken)]
    steps += [("testing", taken + 5)] if tested else []
    steps += [("merging", merged - 5), ("merged", merged), ("resolving", out)]
    lines = _lines("10001", [*steps, ("verdict", out + 60)])
    members = []
    for n in range(draw(st.integers(0, 5))):
        asked = float(draw(st.integers(1, int(taken) + 1)))
        at = float(draw(st.integers(int(merged), int(out))))
        members.append((asked, at))
        lines += _lines(
            f"1010{n}", [("armed", asked - 1), ("queued", asked), ("merged", at)]
        )
    return lines, (merged - taken, out - merged), members


@given(_batch())
def test_a_holders_time_merging_its_members_is_kept_apart_from_its_hold(batch):
    lines, (hold, merging), members = batch
    holder, *stacked = records.landings(lines, -10, 10_000)
    assert [(a.held, a.merging_members, a.merged) for a in holder.asks] == [
        (hold, merging, True)
    ]
    got = [
        (a.asked, a.asked + a.queued, a.held, a.merged)
        for la in stacked
        for a in la.asks
    ]
    assert sorted(got) == sorted((asked, at, None, True) for asked, at in members)


_CAPPED = next(p for p in simulator.POLICIES if p.capped)
# 10001 runs its draft from 5 and merges at 300; the draft 10002 asks behind it at 20.
_PIPELINE = [
    Landing(
        "daniel-box",
        "10001",
        (Ask(0.0, 0.0, held=300.0, draft=True, merged=True, lead=5.0, testing=285.0),),
    ),
    Landing(
        "daniel-box",
        "10002",
        (Ask(20.0, 0.0, held=300.0, draft=True, merged=True, testing=290.0),),
    ),
]
_ACTIONS = st.lists(
    st.builds(
        lambda start, length, ci: jobs.ActionsRun(start, start + length, ci),
        st.integers(0, 400).map(float),
        st.integers(1, 600).map(float),
        st.booleans(),
    ),
    max_size=4,
)


@given(_ACTIONS)
@example([jobs.ActionsRun(200.0, 400.0, ci=False)])
def test_no_next_grant_falls_in_another_runs_first_fanout(actions):
    holder, draft = simulator.replay(_PIPELINE, _CAPPED, actions).takes
    if draft.taken >= holder.released:
        return
    young = [
        run
        for run in actions
        if run.started
        <= draft.taken
        < min(run.ended, run.started + queue_machine.RUN_FANOUT_S)
    ]
    assert not young, draft.taken


@st.composite
def _crowd(draw: st.DrawFn) -> list[Landing]:
    """Landings that ask within minutes of each other and each hold the turn up to two hours."""
    landings = []
    for at in range(draw(st.integers(2, 6))):
        asked = float(draw(st.integers(0, 600)))
        held = float(draw(st.integers(20, 7000)))
        draft = draw(st.booleans())
        testing = held - 10 if draft else 0.0
        ask = Ask(
            asked,
            0.0,
            held=held,
            draft=draft,
            merged=draw(st.booleans()),
            lead=5.0,
            testing=testing,
        )
        kind = draw(st.sampled_from([Kind.K8S, Kind.QUIET, Kind.OTHER]))
        landings.append(Landing("daniel-box", str(10090 + at), (ask,), kind=kind))
    return landings


# Each of the three holds the turn for 3000 s, so 10092 would wait about 6000 s.
_QUEUE_PAST_THE_TIMEOUT = [
    Landing(
        "daniel-box", str(10090 + at), (Ask(at * 10.0, 0.0, held=3000.0, merged=True),)
    )
    for at in range(3)
]


@given(_crowd())
@example(_QUEUE_PAST_THE_TIMEOUT)
def test_no_wait_for_the_turn_replays_past_merge_timeout(landings):
    for policy in simulator.POLICIES:
        day = simulator.replay(landings, policy)
        assert max(day.waits) <= CI_TIMEOUT_S, policy.name


_PIPELINED = next(p for p in simulator.POLICIES if p.depth > 1 and not p.capped)


@given(
    held=st.integers(CI_TIMEOUT_S + 700, 2 * CI_TIMEOUT_S),
    asked=st.integers(1, 600),
    testing=st.integers(10, 2 * CI_TIMEOUT_S),
)
def test_a_grant_that_outlasts_merge_timeout_runs_in_ahead_until_it(
    held, asked, testing
):
    # 10090 holds the turn past 10091's timeout, so 10091 runs under `next` until then.
    holder, draft = (
        Landing(
            "daniel-box",
            pr,
            (Ask(at, 0.0, held=hold, draft=True, merged=True, testing=run),),
        )
        for pr, at, hold, run in [
            ("10090", 0.0, float(held), float(held - 10)),
            ("10091", float(asked), 100.0, float(testing)),
        ]
    )
    day = simulator.replay([holder, draft], _PIPELINED)
    assert day.waits[1] == CI_TIMEOUT_S
    assert (asked, asked + min(testing, CI_TIMEOUT_S)) in day.runs
    assert [t.pr for t in day.takes] == ["10090"]
    assert len(day.merged) == 2


# 10001 runs its draft from 5 and merges at 600, with the line behind it.
_HOLDER = Landing(
    "daniel-box",
    "10001",
    (Ask(0.0, 0.0, held=600.0, draft=True, merged=True, lead=5.0, testing=590.0),),
)


@given(
    wait=st.integers(1, CI_TIMEOUT_S),
    alone=st.integers(10, 900),
    merged=st.booleans(),
    draft=st.booleans(),
)
def test_a_landing_that_went_on_without_the_turn_reads_as_it_ended(
    wait, alone, merged, draft
):
    went = 10.0 + wait
    end = went + alone
    ending = [("merged", end), ("resolving", end)] if merged else []
    lines = _landing(
        "10080",
        ("armed", 9.0),
        ("queued", 10.0),
        ("no-turn", went),
        ("merging", went + 5),
        *ending,
        ("verdict", end + 60),
        draft=draft,
    )
    [landing] = records.landings(lines, -10, 100_000)
    [ask] = landing.asks
    assert (ask.queued, ask.held, ask.merged, ask.draft) == (wait, None, merged, draft)
    assert ask.without_turn == (alone if merged else alone + 60)
    for policy in simulator.POLICIES:
        day = simulator.replay([_HOLDER, landing], policy)
        stacked = {pr for take in day.takes for pr in take.stacked}
        if not draft:
            assert "10080" not in stacked, policy.name
        assert len(day.merged) == 1 + merged, policy.name
