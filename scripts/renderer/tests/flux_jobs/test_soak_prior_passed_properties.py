"""When `last-good`'s reports prove a revision passed after an old ReplicaSet was created.

`last-good` moves once to the base, and kube-state-metrics reports each move up to `GAP` seconds
late. Prometheus holds reports from `oldest` on, which may be later than the ReplicaSet. The
property tests run under the profile `tests/hypothesis_profiles.py` loads.
"""

from hypothesis import given
from hypothesis import strategies as st

from _soak_world import LAST_GOOD, SCRAPE, T0, World
from soak_prior import has_passed

GAP = 2 * SCRAPE
OTHER = "last-good@sha256:" + "1" * 64
_AGO = st.integers(min_value=0, max_value=5000)


@given(created=_AGO, moved=_AGO, oldest=_AGO, late=st.integers(0, GAP - 1))
def test_a_pass_is_seen_only_after_the_replicaset_and_whenever_reports_show_it(
    created, moved, oldest, late
):
    """Every argument but `late` is seconds before T0."""
    world = World()
    reports = [T0 - ago for ago in range(0, oldest + 1, SCRAPE)]
    seen = T0 - moved + late
    world.last_good_stores = {
        OTHER: [at for at in reports if at < seen],
        LAST_GOOD: [at for at in reports if at >= seen],
    }
    passed = has_passed(world.reads(), T0 - created, T0, LAST_GOOD, GAP)
    if passed:
        assert moved < created
    if min(created - GAP, oldest) - max(moved - late, 0) > SCRAPE:
        assert passed
