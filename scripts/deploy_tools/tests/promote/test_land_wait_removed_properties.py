"""`land_wait` gives up on an absent service exactly when the applied bundle still lists it.

The seed and the example count come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_land_wait_removed_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from _land_wait_fakes import D, M, P, Sim, at
from deploy_tools.promote_lib import wait as promote_wait

SERVICES = ("bento-pdf", "pihole", "sonarr", "texbrain")
SUBSETS = st.sets(st.sampled_from(SERVICES))


def _digests(names, footprint: str) -> dict:
    return {name: {"own": footprint, "footprint": footprint} for name in names}


@given(changed=SUBSETS, live=SUBSETS, listed=SUBSETS)
def test_only_a_listed_and_absent_service_keeps_the_wait_going(changed, live, listed):
    sim = Sim(
        polls=[at(D, *sorted(live))],
        published={
            P: _digests(SERVICES, "old"),
            M: _digests(SERVICES, "old") | _digests(changed, "new"),
            D: _digests(listed, "new"),
        },
    )
    result = promote_wait.land_wait(sim.reads(), M, [], timeout_s=0)
    absent = changed - live
    assert result.verdict == ("gave-up" if absent & listed else "settled")
    assert set(result.tags) == changed - (absent - listed)
