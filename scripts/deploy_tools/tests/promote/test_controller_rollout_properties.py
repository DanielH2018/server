"""`controller_rollout.Window` over any elapsed time: `flux` has a grace and `soak` has none.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_controller_rollout_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.promote_lib import controller_rollout as cr
from deploy_tools.promotion_window import VERIFY_CAP_S

EXPECTED = frozenset({"homelab", "flux", "soak", "sonarr"})
TIMES = st.integers(0, VERIFY_CAP_S)


@given(first=TIMES, elapsed=TIMES, others=st.sets(st.sampled_from(sorted(EXPECTED))))
def test_a_soak_failure_stays_provisional_and_a_flux_one_ends_with_its_grace(
    first, elapsed, others
):
    failed = others | {"soak"}
    window = cr.Window()
    window.provisional(EXPECTED, failed, first)
    provisional = window.provisional(EXPECTED, failed, first + elapsed)
    assert "soak" in provisional
    assert ("flux" in provisional) == ("flux" in failed and elapsed < cr.GRACE_S)
    assert provisional <= {"flux", "soak"}
