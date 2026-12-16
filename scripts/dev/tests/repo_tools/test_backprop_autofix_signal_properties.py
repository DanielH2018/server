"""`autofix_signal.source` over generated action lines from each actuator.

The first version cited the Sonarr and Radarr reason code for every line, so a Lidarr dead
torrent's finding sent the reader to a Sonarr profile. These draw reasons in each actuator's
shape and check that each lands on the actuator that writes it.
"""

from hypothesis import given
from hypothesis import strategies as st

from dev.backprop_lib import autofix_signal
from dev.backprop_lib.autofix_signal import ARR_QUEUE, DEAD_TORRENT, FAILED_IMPORT

_HOURS = st.floats(0, 500, allow_nan=False)


@st.composite
def _dead_torrent_reason(draw) -> str:
    """A reason in `lidarr_stalls.DeadRecord.reason`'s shape."""
    state = draw(st.sampled_from(["stalledDL", "metaDL"]))
    progress = draw(st.floats(0, 1))
    return (
        f"{state}, {progress:.0%}, running {draw(_HOURS):.1f}h, "
        f"no data for {draw(_HOURS):.1f}h"
    )


_IMPORT_REASON = st.one_of(
    st.just("album is already complete, so this was a failed upgrade"),
    st.integers(0, 200).map(lambda n: f"no release fits its {n} matched files"),
)


@given(app=st.sampled_from(["Sonarr", "Radarr"]), reason=st.text())
def test_a_sonarr_or_radarr_reason_is_the_queue_actuators(app, reason):
    assert autofix_signal.source(app, reason) == ARR_QUEUE


@given(reason=_dead_torrent_reason())
def test_a_lidarr_stall_reason_is_the_dead_torrent_actuators(reason):
    assert autofix_signal.source("Lidarr", reason) == DEAD_TORRENT


@given(reason=_IMPORT_REASON)
def test_a_lidarr_import_reason_is_the_import_actuators(reason):
    assert autofix_signal.source("Lidarr", reason) == FAILED_IMPORT
