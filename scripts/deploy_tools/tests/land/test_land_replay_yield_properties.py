"""Properties of the yields the replay decides itself, over generated records.

A serial PR's asks that ended in a yield join the ask after them, because the replay asks
`schedule` for the yield itself. Whatever the yields, the landing keeps an ask that follows
the gap of its first one and rejoins and ends as its last one did, and every policy replays
it. A landing out of the turn rejoins on the poll grid of its recorded rejoin.
The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land/test_land_replay_yield_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.options import MERGE_POLL_S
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
def test_a_serial_landing_keeps_its_first_gap_and_its_last_ask(landing):
    asks = simulator._replayed_asks(landing, ())
    assert asks, landing
    assert asks[0].gap == landing.asks[0].gap
    assert (asks[-1].asked, asks[-1].held, asks[-1].merged) == (
        landing.asks[-1].asked,
        landing.asks[-1].held,
        landing.asks[-1].merged,
    )


@given(
    to_verdict=st.integers(11, 600),
    rejoined=st.floats(0, 900, allow_nan=False),
)
def test_a_landing_out_of_the_turn_rejoins_on_the_grid_of_its_recorded_rejoin(
    to_verdict, rejoined
):
    verdict = 100.0 + to_verdict
    serial = Landing(
        "daniel-box",
        "10031",
        (Ask(0.0, 0.0, 0.0, 100.0, merged=True),),
        kind=Kind.SERIAL,
        past_merge=(100.0, verdict),
    )
    rejoin = verdict + rejoined
    k8s = Landing(
        "daniel-box",
        "10032",
        (
            Ask(20.0, 80.0, 0.0, 5.0, yielded=True),
            Ask(rejoin, 0.0, rejoin - 105.0, 5.0),
        ),
        kind=Kind.K8S,
    )
    for policy in simulator.POLICIES:
        day = simulator.replay([serial, k8s], policy)
        take = next(t for t in day.takes if t.pr == "10032")
        assert take.asked >= verdict, policy.name
        off_grid = (take.asked - rejoin) % MERGE_POLL_S
        assert min(off_grid, MERGE_POLL_S - off_grid) < 1e-6, policy.name


@given(_serial_landing())
@example(TWO_YIELDS)
def test_every_policy_replays_a_serial_landing_whatever_its_yields(landing):
    for policy in simulator.POLICIES:
        day = simulator.replay([landing], policy)
        assert len(day.waits) == 1, policy.name
