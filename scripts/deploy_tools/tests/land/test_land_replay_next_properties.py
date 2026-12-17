"""Properties of the `next` grant the replay gives under a pipelined policy, over generated records.

Under the job cap, no landing takes the `next` grant while another workflow's run is young
enough to count as a peak. A landing under the `next` grant whose holder outlasts its timeout
runs its batch in Ahead until the timeout. No landing takes the `next` grant on the tip of a
holder whose run waits out a red batch ahead of it before that run starts again, at the
holder's first poll after the release ahead.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_next_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.options import CI_TIMEOUT_S
from deploy_tools.land_lib.sim import jobs, simulator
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
    heard = simulator.first_poll(grant_asked, red_hold)
    assert (heard + lead, heard + lead + 800) in day.runs
    assert takes["10094"].taken < takes["10093"].released
    assert takes["10094"].taken >= heard + lead
