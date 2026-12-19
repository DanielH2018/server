"""Properties of the `next` grant the replay gives under a pipelined policy, over generated records.

Under the job cap, no landing takes the `next` grant while another workflow's run is young
enough to count as a peak. A landing under the `next` grant whose holder outlasts its timeout
runs its batch in Ahead until the timeout. No landing takes the `next` grant on the tip of a
holder whose run waits out a red batch ahead of it before that run starts again, at the
holder's first poll after the release ahead. Once a holder's red batch splits, no younger
draft takes the `next` grant while a member of that batch stands in the line before it.
A landing that waits again after a step out of the turn, one its record shows or one the
replay decides, takes no `next` grant. While a hold holds, no PR it bars joins a batch,
takes the `next` grant, or stacks a batch of its own as it takes the turn.
A landing under the `next` grant whose holder's batch splits gives the grant up, and takes
the turn by its ticket, after the older members of that batch. A draft whose start a rule
refused `queue_machine.START_TRIES` times on one holder's tip takes no `next` grant on it.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_next_properties.py
"""

from dataclasses import replace

from hypothesis import assume, example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.options import CI_TIMEOUT_S, MERGE_POLL_S
from deploy_tools.land_lib.sim import jobs, simulator, waiters
from deploy_tools.land_lib.sim.records import Ask, Landing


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


@given(
    red_hold=st.integers(60, 600),
    lead=st.integers(1, 120),
    grant_asked=st.integers(5, 59),
    third_asked=st.integers(60, 900),
)
@example(red_hold=300, lead=60, grant_asked=10, third_asked=290)
def test_no_next_grant_stacks_on_a_tip_whose_run_waits_out_a_red_batch_ahead(
    red_hold, lead, grant_asked, third_asked
):
    # 10093 runs under `next` on 10092's red batch, so it runs again from its first poll
    # after 10092's release.
    asks = [
        Ask(0.0, 0.0, held=float(red_hold), draft=True, lead=5.0, testing=50.0),
        Ask(
            float(grant_asked),
            0.0,
            held=900.0,
            draft=True,
            merged=True,
            lead=float(lead),
            testing=800.0,
        ),
        Ask(
            float(min(third_asked, red_hold + 299)),
            0.0,
            held=60.0,
            draft=True,
            merged=True,
            testing=50.0,
        ),
    ]
    landings = [
        Landing("daniel-box", str(10092 + at), (ask,)) for at, ask in enumerate(asks)
    ]
    day = simulator.replay(landings, _PIPELINED)
    takes = {t.pr: t for t in day.takes}
    heard = waiters.first_poll(grant_asked, red_hold, MERGE_POLL_S)
    assert (heard + lead, heard + lead + 800) in day.runs
    assert takes["10094"].taken < takes["10093"].released
    assert takes["10094"].taken >= heard + lead


@given(
    split=st.integers(30, 500),
    asked_after=st.integers(0, 400),
    recorded=st.booleans(),
    merged=st.booleans(),
)
@example(split=300, asked_after=60, recorded=True, merged=False)
@example(split=300, asked_after=60, recorded=False, merged=True)
def test_no_younger_draft_takes_next_while_a_member_of_a_split_batch_stands_before_it(
    split, asked_after, recorded, merged
):
    # 10101 takes the turn at 125 and stacks 10102, which never merges. Its batch splits
    # where its record shows, or at the end of its recorded hold when it merged and runs
    # its draft again. 10103 asks after the split, while 10101 still holds the turn.
    hold = float(split) + 500.0 if recorded else float(split)
    holder = Ask(
        5.0,
        120.0,
        held=hold,
        draft=True,
        merged=merged or not recorded,
        lead=5.0,
        testing=hold - 10.0,
        split=float(split) if recorded else None,
    )
    split_at = 125.0 + (5.0 + split if recorded else hold)
    landings = [
        Landing("daniel-box", "10100", (Ask(0.0, 0.0, held=100.0),)),
        Landing("daniel-box", "10101", (holder,)),
        Landing("daniel-box", "10102", (Ask(10.0, 0.0, draft=True),)),
        Landing(
            "daniel-box",
            "10103",
            (
                Ask(
                    split_at + asked_after % (split - 20),
                    0.0,
                    held=300.0,
                    draft=True,
                    merged=True,
                    testing=290.0,
                ),
            ),
        ),
    ]
    takes = {t.pr: t for t in simulator.replay(landings, _PIPELINED).takes}
    assert takes["10101"].stacked == ("10102",)
    assert takes["10103"].taken >= takes["10102"].taken


# 10112 asks behind 10111's older ticket, and first polls a free turn one poll later.
_HOLDER_ASKS = 110.0


def _steps_out(decided: bool, gap: int, held: int) -> list[Landing]:
    """10111 steps out of the turn, and waits again while the draft 10112 holds it.

    With `decided`, the replay decides the step out: 10111's merge is barred while the serial
    landing 10110 runs, from 100 to 100 + `gap`. Otherwise its record shows it stepped out of
    the turn it took at 0, and it waits again `gap` seconds later.
    """
    again = Ask(0.0, 0.0, held=300.0, draft=True, merged=True, testing=290.0)
    if decided:
        serial = Ask(0.0, 0.0, held=100.0, merged=True)
        first = Ask(20.0, 80.0, held=5.0, draft=True, yielded=True)
        rejoin = 100.0 + gap
        stepping = [
            Landing(
                "daniel-box",
                "10110",
                (serial,),
                kind=Kind.SERIAL,
                past_merge=(100.0, 100.0 + gap),
            ),
            Landing(
                "daniel-box",
                "10111",
                (first, replace(again, asked=rejoin, gap=rejoin - 105.0)),
                kind=Kind.K8S,
            ),
        ]
        asked = _HOLDER_ASKS
    else:
        first = Ask(0.0, 0.0, held=5.0, draft=True, yielded=True)
        stepping = [
            Landing(
                "daniel-box",
                "10111",
                (first, replace(again, asked=5.0 + gap, gap=float(gap))),
            )
        ]
        asked = 1.0
    holder = Ask(
        asked,
        0.0,
        held=float(held),
        draft=True,
        merged=True,
        lead=5.0,
        testing=float(held - 10),
    )
    return [*stepping, Landing("daniel-box", "10112", (holder,), kind=Kind.QUIET)]


@given(
    decided=st.booleans(),
    gap=st.integers(30, 300),
    held=st.integers(700, 1500),
)
@example(decided=True, gap=200, held=900)
@example(decided=True, gap=41, held=700)
@example(decided=False, gap=60, held=900)
def test_a_landing_that_waits_again_after_a_step_out_takes_no_next_grant(
    decided, gap, held
):
    # A re-ask on 10112's first poll stands beside it in the free turn, and its older ticket takes it.
    assume(not decided or 100 + gap != _HOLDER_ASKS + MERGE_POLL_S)
    takes = simulator.replay(_steps_out(decided, gap, held), _PIPELINED).takes
    holder = next(t for t in takes if t.pr == "10112")
    again = [t for t in takes if t.pr == "10111" and t.taken > holder.taken]
    assert again and all(t.taken >= holder.released for t in again)


@given(start=st.integers(0, 900), length=st.integers(1, 1200))
@example(start=0, length=1200)
def test_no_pr_a_hold_bars_joins_a_batch_or_starts_one_while_the_hold_holds(
    start, length
):
    # 10120 holds the turn from 0 with its draft's run; the drafts 10121 (k8s) and 10122
    # (quiet) ask behind it, and each may take the `next` grant or be stacked.
    landings = [
        Landing(
            "daniel-box",
            pr,
            (
                Ask(
                    at,
                    0.0,
                    held=held,
                    draft=True,
                    merged=True,
                    lead=5.0,
                    testing=held - 10,
                ),
            ),
            kind=kind,
        )
        for pr, at, held, kind in [
            ("10120", 0.0, 600.0, Kind.OTHER),
            ("10121", 1.0, 300.0, Kind.K8S),
            ("10122", 2.0, 300.0, Kind.QUIET),
        ]
    ]
    end = float(start + length)
    day = simulator.replay(landings, _PIPELINED, holds=[(float(start), end)])
    held = [t for t in day.takes if start <= t.taken < end]
    assert not any("10121" in t.stacked for t in held)
    for take in (t for t in held if t.pr == "10121"):
        assert not take.stacked
        assert not any(
            o.taken <= take.taken < o.released for o in day.takes if o is not take
        )


@given(
    split=st.integers(30, 500),
    asked_after=st.integers(0, 1000),
    recorded=st.booleans(),
)
@example(split=300, asked_after=60, recorded=True)
@example(split=300, asked_after=60, recorded=False)
def test_a_landing_under_next_whose_holders_batch_splits_takes_the_turn_by_ticket(
    split, asked_after, recorded
):
    # 10131 takes the turn at 125, stacks the older draft 10132, which never merges, and
    # publishes its tip at 130. Its batch splits where its record shows, or at the end of
    # its recorded hold. 10133 asks for the `next` grant between the tip and the split.
    hold = float(split) + 500.0 if recorded else float(split)
    holder = Ask(
        5.0,
        120.0,
        held=hold,
        draft=True,
        merged=True,
        lead=5.0,
        testing=hold - 10.0,
        split=float(split) if recorded else None,
    )
    split_at = 125.0 + (5.0 + split if recorded else hold)
    asked = 131.0 + asked_after % (split_at - 131.0)
    landings = [
        Landing("daniel-box", "10130", (Ask(0.0, 0.0, held=100.0),)),
        Landing("daniel-box", "10131", (holder,)),
        Landing("daniel-box", "10132", (Ask(10.0, 0.0, draft=True),)),
        Landing(
            "daniel-box",
            "10133",
            (Ask(asked, 0.0, held=300.0, draft=True, merged=True, testing=290.0),),
        ),
    ]
    takes = {t.pr: t for t in simulator.replay(landings, _PIPELINED).takes}
    assert takes["10131"].stacked == ("10132",)
    assert takes["10133"].taken >= takes["10132"].taken >= takes["10131"].released


@given(
    start=st.integers(0, 300),
    length=st.integers((queue_machine.START_TRIES + 1) * MERGE_POLL_S, 250),
)
@example(start=20, length=100)
def test_a_draft_refused_start_tries_starts_on_one_tip_takes_no_next_grant_on_it(
    start, length
):
    # 10140 holds the turn from 0 to 600 with its draft's run and publishes its tip at 5.
    # The k8s draft 10141 asks just after a hold begins and polls for the `next` grant
    # every MERGE_POLL_S. The hold bars its start on START_TRIES polls, then clears.
    landings = [
        Landing(
            "daniel-box",
            pr,
            (
                Ask(
                    at,
                    0.0,
                    held=held,
                    draft=True,
                    merged=True,
                    lead=5.0,
                    testing=held - 10,
                ),
            ),
            kind=kind,
        )
        for pr, at, held, kind in [
            ("10140", 0.0, 600.0, Kind.OTHER),
            ("10141", start + 1.0, 300.0, Kind.K8S),
        ]
    ]
    hold = (float(start), float(start + length))
    holder, draft = simulator.replay(landings, _PIPELINED, holds=[hold]).takes
    assert draft.taken >= holder.released
