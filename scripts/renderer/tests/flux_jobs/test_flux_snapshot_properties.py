"""Which snapshots of a volume `flux_snapshot` keeps, over drawn histories of its runs.

For `covering`, each run left a snapshot named for the version it preceded, and that snapshot is
ready, unready or being deleted. The version may return to an earlier one, as a revert does.
For `retained`, each run deploys an app image and then prunes, so the test sees what a prune
costs the ones after it. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.
"""

from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from flux_snapshot import RETAIN_FLOOR, Snapshot, covering, retained, snapshot_name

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
        "",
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
        Snapshot("daily-1", VOLUME, "2026-12-01T00:00:00Z", True, False, 0, ""),
    ]
    listed = data.draw(st.permutations(runs + unrelated))
    expected = runs[-1] if history and history[-1] == (deploying, READY) else None
    assert covering(listed, VOLUME, TAG, deploying, CLAIM) == expected


_IMAGES = st.sampled_from(["app:1", "app:2", "app:3"])


def _copy(name: str, image: str, ready: bool = True) -> Snapshot:
    return Snapshot(name, VOLUME, "", ready, False, 0, image)


@given(
    st.integers(0, RETAIN_FLOOR),
    _IMAGES,
    st.lists(st.tuples(_IMAGES, st.booleans()), min_size=1, max_size=10),
)
def test_the_copy_from_before_the_last_image_change_outlives_every_later_prune(
    unrecorded, running, revisions
):
    # The first run after the image is recorded finds copies that record none, and writes the
    # running image on the newest.
    live = [_copy(f"old-{n}", "") for n in range(unrecorded)]
    live[:1] = [_copy("old-0", running)] if live else []
    before_change = None
    for n, (image, first_try_failed) in enumerate(revisions):
        if first_try_failed:
            live.insert(0, _copy(f"unready-{n}", image, ready=False))
        live.insert(0, _copy(f"run-{n}", image))
        if image != running:
            before_change, running = live[0], image
        kept = retained(live, image, RETAIN_FLOOR)
        assert kept[:2] == live[:2]
        assert len(kept) == min(len(live), RETAIN_FLOOR)
        assert before_change is None or before_change in kept
        live = kept


@given(st.lists(st.booleans(), min_size=1, max_size=8), _IMAGES)
def test_among_copies_that_record_no_image_the_oldest_ready_one_is_kept(ready, image):
    older = [_copy(f"old-{n}", "", ready=r) for n, r in enumerate(ready)]
    live = [_copy("run", image), *older]
    kept = retained(live, image, RETAIN_FLOOR)
    assert [s for s in live if s.ready][-1] in kept
    assert kept[:2] == live[:2]
