"""Which pods the soak judges when source-controller re-stamps `homelab`'s artifact past R's apply.

R applies at `_soak_world.T0`. The artifact's `lastUpdateTime` and the soak pod's creation are
each drawn at or after it, in either order. One authelia pod restarts after its first Ready:
it is born at or after the earlier of the two stamps, or before R's apply. The property tests
run under the profile `tests/hypothesis_profiles.py` loads.
"""

from hypothesis import given
from hypothesis import strategies as st

import flux_soak
from _soak_world import SCRAPE, SERVICES, T0, R, World, pod, restart

OWN_POD = "soak-abc-x1"
INPUTS = flux_soak.Inputs(
    revision=R,
    services=SERVICES,
    stabilise_seconds=60,
    scrape_seconds=SCRAPE,
    wait_seconds=600,
    own_pod=OWN_POD,
)
_AFTER_APPLY = st.integers(min_value=0, max_value=600)


def _verdict(stamped: int, created: int, born: float) -> list[str]:
    """The services the soak fails when the authelia pod restarting after Ready was `born`."""
    world = World()
    world.now = T0 + 1300
    world.homelab_updated = T0 + stamped
    world.pods["flux-system"] = [pod("flux-system", OWN_POD, created=T0 + created)]
    app = pod("authelia", "authelia-1", created=born, ready=born + 20)
    restart(app, born + 40)
    world.pods["authelia"] = [app]
    world.ready_samples = lambda p: [[born + 30, str(born + 20)]]
    return flux_soak.soak(world.reads(), INPUTS).services()


@given(_AFTER_APPLY, _AFTER_APPLY, st.integers(min_value=0, max_value=100))
def test_a_pod_born_since_the_earlier_stamp_is_judged(stamped, created, after):
    born = T0 + min(stamped, created) + after
    assert _verdict(stamped, created, born) == ["authelia"]


@given(_AFTER_APPLY, _AFTER_APPLY, st.integers(min_value=1, max_value=100))
def test_a_pod_born_before_rs_apply_is_never_judged(stamped, created, before):
    assert _verdict(stamped, created, T0 - before) == []
