"""Which Kustomizations `failing_before` reads as failing before R, over any readiness history.

The reports of both objects are `STEP` apart, the last at T0. `homelab` held the base
up to one of those reports and a revision that never passed after it.
"""

from hypothesis import given
from hypothesis import strategies as st

from _soak_world import BASE_ARTIFACT, LAST_GOOD, T0, World
from soak_prior import FAILING_SECONDS, failing_before

STEP = FAILING_SECONDS // 3

_HISTORY = st.lists(st.sampled_from(["True", "False", "Unknown"]), max_size=8)


def _failing(history: list[str]) -> bool:
    """Whether the history ends in a run without a True that began with a False long enough ago."""
    run = "".join(state[0] for state in history).rpartition("T")[2].lstrip("U")
    return (len(run) - 1) * STEP >= FAILING_SECONDS


@given(history=_HISTORY, other=_HISTORY, unpassed=st.integers(0, 8))
def test_only_a_failure_at_the_base_that_lasts_to_t0_counts(history, other, unpassed):
    """`unpassed` is how many of the last reports came after `homelab` left the base."""

    def dated(states: list[str]) -> list[tuple[float, str]]:
        first = T0 - STEP * (len(states) - 1)
        return [(first + STEP * i, state) for i, state in enumerate(states)]

    world = World()
    world.readiness = {"app": dated(history), "app-verify": dated(other)}
    world.stores = {
        BASE_ARTIFACT: [T0 - STEP * ago for ago in range(unpassed, 10)],
        "prod@sha256:" + "3" * 64: [T0 - STEP * ago for ago in range(unpassed)],
    }
    expected = {
        name
        for name, states in (("app", history), ("app-verify", other))
        if _failing(states) and _failing(states[: max(len(states) - unpassed, 0)])
    }
    names = ["app", "app-verify"]
    assert failing_before(world.reads(), names, T0, LAST_GOOD) == expected
