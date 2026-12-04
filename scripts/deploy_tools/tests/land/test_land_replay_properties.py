"""Properties of the asks the replay serves for a serial landing, over generated records.

A serial PR's asks that ended in a yield join the ask after them, because the replay asks
`schedule` for the yield itself. Whatever the yields, the landing keeps an ask that starts
where its first one did and ends as its last one did, and every policy replays it. Whatever
landings run before it, a serial PR merges while no other landing is past its merge.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.sim import simulator
from deploy_tools.land_lib.sim.records import Ask, Landing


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
        to_verdict = float(draw(st.integers(1, 900)))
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


@given(_serial_among_merges())
def test_a_serial_pr_never_merges_while_another_landing_is_past_its_merge(landings):
    to_verdict = {la.pr: la.past_merge[1] for la in landings}
    for policy in simulator.POLICIES:
        takes = simulator.replay(landings, policy).takes
        serial = next(t.released for t in takes if t.pr == "10050")
        spans = [
            (t.released, t.released + to_verdict[t.pr])
            for t in takes
            if t.pr != "10050"
        ]
        assert not any(start <= serial < end for start, end in spans), policy.name
