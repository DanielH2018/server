"""When `flux_snapshot.covering` keeps a volume's newest snapshot instead of asking for a new one.

A drawn history is the runs one volume saw: each left a snapshot named for the version it
preceded, and that snapshot is ready, unready or being deleted. The version may return to an
earlier one, as a revert does. The property test runs under the profile
`tests/hypothesis_profiles.py` loads.
"""

from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from flux_snapshot import Snapshot, covering, snapshot_name

TAG, CLAIM, VOLUME = "sonarr", "sonarr-config", "pvc-1"
VERSIONS = ("0a1b2c3d", "ffffffff", "05094468")
READY, UNREADY, REMOVED = "ready", "unready", "removed"
_RUN = st.tuples(
    st.sampled_from(VERSIONS), st.sampled_from([READY, READY, UNREADY, REMOVED])
)
_START = datetime(2026, 10, 1, tzinfo=timezone.utc)


def _snapshot(tag: str, volume: str, version: str, state: str, minute: int) -> Snapshot:
    at = _START + timedelta(minutes=minute)
    return Snapshot(
        snapshot_name(tag, version, CLAIM, f"{at:%Y%m%d%H%M%S}"),
        volume,
        f"{at:%Y-%m-%dT%H:%M:%SZ}",
        state == READY,
        state == REMOVED,
        0,
    )


@given(st.lists(_RUN, max_size=6), st.sampled_from(VERSIONS), st.data())
def test_a_snapshot_is_kept_only_when_the_last_run_left_a_ready_one_of_this_version(
    history, deploying, data
):
    runs = [
        _snapshot(TAG, VOLUME, version, state, minute)
        for minute, (version, state) in enumerate(history)
    ]
    later = len(history)
    unrelated = [
        _snapshot(TAG, "pvc-2", deploying, READY, later),
        _snapshot("radarr", VOLUME, deploying, READY, later),
        Snapshot("daily-1", VOLUME, "2026-12-01T00:00:00Z", True, False, 0),
    ]
    listed = data.draw(st.permutations(runs + unrelated))
    expected = runs[-1].name if history and history[-1] == (deploying, READY) else None
    assert covering(listed, VOLUME, TAG, deploying, CLAIM) == expected
